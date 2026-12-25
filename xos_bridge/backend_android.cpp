#include "xos_backend.h"
#include "engine.h"
#include "wonder_wire.h"
#include "exclusive_handoff.h"
#include <cerrno>
#include <chrono>
#include <dlfcn.h>
#include <fstream>
#include <cstdio>
#include <cstring>
#include <ifaddrs.h>
#include <net/if.h>
#include <netinet/in.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <spawn.h>
#include <thread>
#include <sys/wait.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>

extern char **environ;

namespace miairdrop {
Result XiaomiBackend::load(const char *path)
{
    if (start_ && stop_ && status_)
        return {0, "XOS backend already loaded"};
    if (library_)
        return {ENOSYS, "required XOS exports were not resolved"};
    if (!std::strcmp(path, "builtin")) {
        start_ = xos_engine_start;
        stop_ = xos_engine_stop;
        status_ = xos_engine_status;
        return {0, "built-in AWDL engine"};
    }
    library_ = dlopen(path, RTLD_NOW | RTLD_LOCAL);
    if (!library_) {
        const char *error = dlerror();
        return {ENOENT, error ? error : "dlopen failed"};
    }
    start_ = reinterpret_cast<int (*)(int)>(dlsym(library_, "domestic_xos_start"));
    stop_ = reinterpret_cast<int (*)()>(dlsym(library_, "domestic_xoscomm_stop"));
    status_ = reinterpret_cast<const char *(*)()>(dlsym(library_, "domestic_xoscomm_get_status"));
    if (!start_ || !stop_ || !status_)
        return {ENOSYS, "Xiaomi XOS library is missing a required export"};
    return {0, "Xiaomi XOS exports resolved"};
}

bool XiaomiBackend::wonder_ready()
{
    std::ifstream input("/proc/sys/net/wonder/wonder_enable");
    std::string enabled;
    std::getline(input, enabled);
    return enabled == "1" && access("/sys/class/ieee80211/wonder", F_OK) == 0 &&
           access("/dev/net/tun", R_OK | W_OK) == 0;
}

bool XiaomiBackend::available()
{
    if (!start_ || !stop_ || !status_ || !wonder_ready() || if_nametoindex("xos0") ||
        if_nametoindex("wondertap0") || if_nametoindex("wonder0") || status() != "STOPPED")
        return false;
    WonderCapabilities capabilities;
    return static_cast<bool>(query_wonder_capabilities(capabilities));
}

namespace {
// Read the actual framework state through the installed system command. A
// bounded child avoids blocking Binder indefinitely or interpreting a service
// error as permission to re-enable ordinary interfaces. Never print SSID data.
Result current_wifi_state(bool &enabled)
{
    int pipefd[2];
    if (pipe2(pipefd, O_CLOEXEC)) return {errno, "cannot create Wi-Fi state query pipe"};
    posix_spawn_file_actions_t actions;
    int error = posix_spawn_file_actions_init(&actions);
    if (error) { close(pipefd[0]); close(pipefd[1]); return {error, "cannot prepare Wi-Fi state query"}; }
    error = posix_spawn_file_actions_adddup2(&actions, pipefd[1], STDOUT_FILENO);
    if (!error) error = posix_spawn_file_actions_adddup2(&actions, pipefd[1], STDERR_FILENO);
    if (!error) error = posix_spawn_file_actions_addclose(&actions, pipefd[0]);
    if (!error) error = posix_spawn_file_actions_addclose(&actions, pipefd[1]);
    char cmd[] = "/system/bin/cmd", wifi[] = "wifi", status[] = "status";
    char *arguments[] = {cmd, wifi, status, nullptr};
    pid_t child = -1;
    if (!error) error = posix_spawn(&child, cmd, &actions, nullptr, arguments, environ);
    posix_spawn_file_actions_destroy(&actions);
    close(pipefd[1]);
    if (error) { close(pipefd[0]); return {error, "cannot start Wi-Fi state query"}; }
    bool complete = false;
    int code = 0;
    std::string output;
    int flags = fcntl(pipefd[0], F_GETFL);
    if (flags < 0 || fcntl(pipefd[0], F_SETFL, flags | O_NONBLOCK)) error = errno;
    auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(2);
    while (!error && std::chrono::steady_clock::now() < deadline) {
        char data[2048];
        ssize_t count;
        while ((count = read(pipefd[0], data, sizeof(data))) > 0) {
            output.append(data, static_cast<size_t>(count));
            if (output.size() > 16384) { error = EOVERFLOW; break; }
        }
        if (count < 0 && errno != EAGAIN && errno != EINTR) error = errno;
        pid_t waited = waitpid(child, &code, WNOHANG);
        if (waited == child) { complete = true; break; }
        if (waited < 0 && errno != EINTR) { error = errno; break; }
        pollfd descriptor{pipefd[0], POLLIN, 0};
        poll(&descriptor, 1, 20);
    }
    if (!complete) {
        close(pipefd[0]);
        kill(child, SIGKILL);
        while (waitpid(child, &code, 0) < 0 && errno == EINTR) {}
        return {error ? error : ETIMEDOUT, "Wi-Fi state query did not complete"};
    }
    // The child can write and exit between our EAGAIN read and waitpid. Drain
    // that final output after reaping instead of treating it as an empty reply.
    char tail[2048];
    ssize_t remaining;
    while ((remaining = read(pipefd[0], tail, sizeof(tail))) > 0) {
        output.append(tail, static_cast<size_t>(remaining));
        if (output.size() > 16384) { error = EOVERFLOW; break; }
    }
    close(pipefd[0]);
    if (error || !WIFEXITED(code) || WEXITSTATUS(code))
        return {error ? error : EIO, "Wi-Fi state query failed"};
    return wifi_framework_state(output, enabled);
}

class AndroidHandoffIo final : public HandoffIo {
public:
    AndroidHandoffIo() : fd_(socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0)) {}
    ~AndroidHandoffIo() override { if (fd_ >= 0) close(fd_); }
    bool allowed() override
    {
        std::string exclusive, stage;
        std::ifstream("/sys/module/qca_cld3_peach_v2/parameters/wonder_exclusive_trial") >> exclusive;
        std::ifstream("/sys/module/wonder/parameters/runtime_stage") >> stage;
        return fd_ >= 0 && geteuid() == 0 && exclusive == "Y" && stage == "2" &&
               XiaomiBackend::wonder_ready() && !if_nametoindex("xos0") &&
               !if_nametoindex("wonder0") && !if_nametoindex("wondertap0");
    }
    Result flags(const char *name, bool &exists, bool &up) override
    {
        exists = if_nametoindex(name) != 0;
        up = false;
        if (!exists) return {0, "interface absent"};
        ifreq request{};
        std::strncpy(request.ifr_name, name, IFNAMSIZ - 1);
        if (ioctl(fd_, SIOCGIFFLAGS, &request)) return {errno, "cannot read ordinary interface flags"};
        up = request.ifr_flags & IFF_UP;
        return {0, "interface flags read"};
    }
    Result set_up(const char *name, bool up) override
    {
        ifreq request{};
        std::strncpy(request.ifr_name, name, IFNAMSIZ - 1);
        if (ioctl(fd_, SIOCGIFFLAGS, &request)) return {errno, "cannot read interface before handoff"};
        request.ifr_flags = up ? request.ifr_flags | IFF_UP : request.ifr_flags & ~IFF_UP;
        if (ioctl(fd_, SIOCSIFFLAGS, &request)) return {errno, "ordinary interface handoff failed"};
        std::fprintf(stderr, "exclusive handoff: %s %s\n", name, up ? "UP" : "DOWN");
        return {0, "ordinary interface state changed"};
    }
    Result ready() override
    {
        auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(2);
        Result result{ENODEV, "fresh provider capabilities are unavailable"};
        do {
            WonderCapabilities capabilities;
            result = query_wonder_capabilities(capabilities);
            if (result) return result;
            std::this_thread::sleep_for(std::chrono::milliseconds(50));
        } while (std::chrono::steady_clock::now() < deadline);
        return result;
    }
private:
    int fd_;
};
}

Result XiaomiBackend::prepare_start()
{
    if (!exclusive_handoff_) return {0, "default startup"};
    if (exclusive_attempted_) return {EALREADY, "exclusive trial requires WLAN reload before another session"};
    if (status() != "STOPPED") return {EBUSY, "native backend is not stopped"};
    if (idle_recycle_) {
        std::string enabled;
        std::ifstream("/sys/module/qca_cld3_peach_v2/parameters/wonder_idle_rearm") >> enabled;
        std::ifstream epoch("/sys/module/qca_cld3_peach_v2/parameters/wonder_transport_epoch");
        if (enabled != "Y" || !(epoch >> transport_epoch_))
            return {EOPNOTSUPP, "verified idle transport retirement is unavailable"};
    }
    AndroidHandoffIo io;
    return prepare_exclusive_handoff(io, &handoff_);
}

Result XiaomiBackend::cancel_prepare()
{
    if (!handoff_.valid) return {0, "no ordinary interface preparation to cancel"};
    if (exclusive_attempted_)
        return {EBUSY, "ordinary interfaces must wait for verified transport retirement"};
    bool enabled = false;
    Result state = current_wifi_state(enabled);
    if (!state) return state;
    AndroidHandoffIo io;
    return restore_exclusive_handoff(io, handoff_, enabled);
}

Result XiaomiBackend::finish_stop()
{
    if (!idle_recycle_) return {0, "one-session trial stopped; WLAN reload still required"};
    if (exclusive_attempted_) {
        if (!stopped()) return {EBUSY, "native resources are still present"};
        const auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(12);
        bool retired = false;
        do {
            unsigned long epoch = 0;
            std::ifstream input("/sys/module/qca_cld3_peach_v2/parameters/wonder_transport_epoch");
            if (!(input >> epoch)) return {EIO, "transport retirement epoch is unavailable"};
            if (epoch > transport_epoch_) { retired = true; break; }
            if (epoch < transport_epoch_) return {ESTALE, "WLAN module lifetime changed during the session"};
            std::this_thread::sleep_for(std::chrono::milliseconds(50));
        } while (std::chrono::steady_clock::now() < deadline);
        if (!retired) return {ETIMEDOUT, "complete normal idle transport teardown was not confirmed"};
        exclusive_attempted_ = false;
        std::fprintf(stderr, "exclusive handoff: clean idle transport retired after epoch %lu\n", transport_epoch_);
    }
    return cancel_prepare();
}

int XiaomiBackend::start(int channel)
{
    if (exclusive_handoff_) exclusive_attempted_ = true;
    return start_ ? start_(channel) : -ENOSYS;
}

static bool xos_link_ready()
{
    ifaddrs *addresses = nullptr;
    if (getifaddrs(&addresses))
        return false;
    bool ready = false, raw_up = false, monitor_up = false;
    for (ifaddrs *entry = addresses; entry; entry = entry->ifa_next) {
        if (entry->ifa_flags & IFF_UP) {
            if (std::string(entry->ifa_name) == "wondertap0") raw_up = true;
            if (std::string(entry->ifa_name) == "wonder0") monitor_up = true;
        }
        if (!entry->ifa_addr || std::string(entry->ifa_name) != "xos0" ||
            !(entry->ifa_flags & IFF_UP) || entry->ifa_addr->sa_family != AF_INET6)
            continue;
        const auto *address = reinterpret_cast<const sockaddr_in6 *>(entry->ifa_addr);
        if (IN6_IS_ADDR_LINKLOCAL(&address->sin6_addr))
            ready = true;
    }
    freeifaddrs(addresses);
    return ready && raw_up && monitor_up;
}

bool XiaomiBackend::wait_ready(int timeout_ms)
{
    auto deadline = std::chrono::steady_clock::now() + std::chrono::milliseconds(timeout_ms);
    do {
        std::string native = status();
        if (native.rfind("RUNNING ", 0) == 0 && native.find("evloop=up") != std::string::npos &&
            xos_link_ready())
            return true;
        if (std::chrono::steady_clock::now() >= deadline)
            break;
        std::this_thread::sleep_for(std::chrono::milliseconds(25));
    } while (true);
    return false;
}

int XiaomiBackend::stop()
{
    return stop_ ? stop_() : -ENOSYS;
}

bool XiaomiBackend::stopped()
{
    return status() == "STOPPED" && !if_nametoindex("xos0") &&
           !if_nametoindex("wondertap0") && !if_nametoindex("wonder0");
}

std::string XiaomiBackend::status()
{
    if (!status_)
        return "UNAVAILABLE";
    const char *result = status_();
    return result ? result : "UNKNOWN";
}
}
