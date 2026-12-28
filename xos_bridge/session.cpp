#include "xos_session.h"
#include <cerrno>

namespace miairdrop {
Result Session::start(uint64_t owner, int channel)
{
    std::lock_guard<std::mutex> guard(mutex_);
    if (!owner)
        return {EINVAL, "client token is required"};
    if (channel != 6 && channel != 149)
        return {EOPNOTSUPP, "only channels 6 and 149 have a verified WLAN configuration path"};
    if (phase_ == Phase::Quarantined)
        return {EBUSY, "previous native session has unresolved resources"};
    if (phase_ == Phase::Running) {
        if (owner_ != owner || channel_ != channel)
            return {EBUSY, "stop the active session before changing its owner or channel"};
        if (backend_.wait_ready(0))
            return {0, "already running"};
        phase_ = Phase::Quarantined;
        last_error_ = ENETDOWN;
        return {ENETDOWN, "active XOS interface is no longer ready"};
    }
    Result prepared = backend_.prepare_start();
    if (!prepared || !backend_.available()) {
        Result failure = prepared ? Result{ENODEV, "Wonder provider, enable switch or clean XOS backend is unavailable"} : prepared;
        Result rollback = backend_.cancel_prepare();
        if (!rollback) {
            phase_ = Phase::Quarantined;
            failure = {rollback.error, failure.message + "; " + rollback.message};
        }
        last_error_ = failure.error;
        return failure;
    }
    owner_ = owner;
    channel_ = channel;
    phase_ = Phase::Starting;
    int native_result = backend_.start(channel);
    if (native_result) {
        std::string failure = "domestic_xos_start returned " + std::to_string(native_result);
        int stop_result = backend_.stop();
        Result restored = (stop_result || !backend_.stopped())
            ? Result{EIO, "native cleanup after failed start is unconfirmed"}
            : backend_.finish_stop();
        if (!restored) {
            phase_ = Phase::Quarantined;
            last_error_ = EIO;
            return {EIO, failure + "; " + restored.message};
        }
        phase_ = Phase::Idle;
        owner_ = 0;
        channel_ = 0;
        last_error_ = 0;
        return {EIO, failure};
    }
    if (!backend_.wait_ready(2500)) {
        Result cleanup = stop_locked();
        if (!cleanup)
            return {cleanup.error, "XOS readiness failed; " + cleanup.message};
        last_error_ = ETIMEDOUT;
        return {ETIMEDOUT, "xos0 did not become UP with IPv6 link-local and an active event loop"};
    }
    phase_ = Phase::Running;
    last_error_ = 0;
    return {0, "running"};
}

Result Session::stop_locked()
{
    if (phase_ == Phase::Idle)
        return {0, "already stopped"};
    int native_result = backend_.stop();
    if (native_result || !backend_.stopped()) {
        phase_ = Phase::Quarantined;
        last_error_ = EIO;
        return {EIO, "native stop or final XOS interface release is unconfirmed"};
    }
    Result restored = backend_.finish_stop();
    if (!restored) {
        phase_ = Phase::Quarantined;
        last_error_ = restored.error;
        return restored;
    }
    phase_ = Phase::Idle;
    owner_ = 0;
    channel_ = 0;
    last_error_ = 0;
    return {0, "stopped"};
}

Result Session::stop()
{
    std::lock_guard<std::mutex> guard(mutex_);
    return stop_locked();
}

Result Session::client_died(uint64_t owner)
{
    std::lock_guard<std::mutex> guard(mutex_);
    if (owner != owner_)
        return {0, "obsolete client death ignored"};
    return stop_locked();
}

std::string Session::status()
{
    std::lock_guard<std::mutex> guard(mutex_);
    if (phase_ == Phase::Idle)
        return "STOPPED";
    if (phase_ == Phase::Running)
        return backend_.status();
    return "FAILED channel=" + std::to_string(channel_) + " errno=" + std::to_string(last_error_);
}

bool Session::owns_resources()
{
    std::lock_guard<std::mutex> guard(mutex_);
    return phase_ != Phase::Idle;
}
}
