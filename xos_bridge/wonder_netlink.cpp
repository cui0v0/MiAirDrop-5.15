#include "wonder_wire.h"
#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstring>
#include <functional>
#include <fstream>
#include <linux/genetlink.h>
#include <linux/netlink.h>
#include <linux/nl80211.h>
#include <poll.h>
#include <net/if.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <unistd.h>
#include <vector>

namespace miairdrop {
using MessageVisitor = std::function<bool(const uint8_t *, size_t)>;

class NetlinkSocket {
public:
    NetlinkSocket()
    {
        descriptor_ = socket(AF_NETLINK, SOCK_RAW | SOCK_CLOEXEC, NETLINK_GENERIC);
        sockaddr_nl local{};
        local.nl_family = AF_NETLINK;
        if (descriptor_ >= 0 && bind(descriptor_, reinterpret_cast<sockaddr *>(&local), sizeof(local))) {
            close(descriptor_);
            descriptor_ = -1;
        }
    }
    ~NetlinkSocket() { if (descriptor_ >= 0) close(descriptor_); }
    Result request(uint16_t family, uint8_t command, bool dump,
                   const std::vector<uint8_t> &payload, const MessageVisitor &visit,
                   bool ack_only = false)
    {
        if (descriptor_ < 0)
            return {ENOTCONN, "generic netlink socket could not be opened"};
        std::vector<uint8_t> request(NLMSG_HDRLEN + GENL_HDRLEN + payload.size());
        nlmsghdr header{};
        header.nlmsg_len = request.size();
        header.nlmsg_type = family;
        header.nlmsg_flags = NLM_F_REQUEST | (dump ? NLM_F_DUMP : NLM_F_ACK);
        header.nlmsg_seq = ++sequence_;
        genlmsghdr generic{};
        generic.cmd = command;
        generic.version = 1;
        std::memcpy(request.data(), &header, sizeof(header));
        std::memcpy(request.data() + NLMSG_HDRLEN, &generic, sizeof(generic));
        std::copy(payload.begin(), payload.end(), request.begin() + NLMSG_HDRLEN + GENL_HDRLEN);
        sockaddr_nl kernel{};
        kernel.nl_family = AF_NETLINK;
        if (sendto(descriptor_, request.data(), request.size(), 0,
                   reinterpret_cast<sockaddr *>(&kernel), sizeof(kernel)) != static_cast<ssize_t>(request.size()))
            return {errno ? errno : EIO, "generic netlink request failed"};
        auto deadline = std::chrono::steady_clock::now() + std::chrono::seconds(1);
        std::vector<uint8_t> buffer(65536);
        while (std::chrono::steady_clock::now() < deadline) {
            auto remaining = std::chrono::duration_cast<std::chrono::milliseconds>(
                deadline - std::chrono::steady_clock::now()).count();
            pollfd waiting{descriptor_, POLLIN, 0};
            int polled = poll(&waiting, 1, static_cast<int>(std::max<int64_t>(remaining, 1)));
            if (polled < 0 && errno == EINTR)
                continue;
            if (polled <= 0)
                return {polled == 0 ? ETIMEDOUT : errno, "generic netlink receive did not complete"};
            sockaddr_nl sender{};
            iovec storage{buffer.data(), buffer.size()};
            msghdr message{};
            message.msg_name = &sender;
            message.msg_namelen = sizeof(sender);
            message.msg_iov = &storage;
            message.msg_iovlen = 1;
            ssize_t received = recvmsg(descriptor_, &message, 0);
            if (received < 0 && errno == EINTR)
                continue;
            if (received < 0)
                return {errno, "generic netlink receive failed"};
            if ((message.msg_flags & MSG_TRUNC) || sender.nl_pid)
                return {EPROTO, "truncated or non-kernel netlink response"};
            size_t offset = 0;
            while (offset < static_cast<size_t>(received)) {
                size_t remaining_bytes = static_cast<size_t>(received) - offset;
                if (remaining_bytes < NLMSG_HDRLEN)
                    return {EPROTO, "short netlink header"};
                nlmsghdr response;
                std::memcpy(&response, buffer.data() + offset, sizeof(response));
                if (response.nlmsg_len < NLMSG_HDRLEN || response.nlmsg_len > remaining_bytes ||
                    NLMSG_ALIGN(response.nlmsg_len) > remaining_bytes)
                    return {EPROTO, "invalid netlink message length"};
                const uint8_t *data = buffer.data() + offset + NLMSG_HDRLEN;
                size_t bytes = response.nlmsg_len - NLMSG_HDRLEN;
                offset += NLMSG_ALIGN(response.nlmsg_len);
                if (response.nlmsg_seq != sequence_)
                    continue;
                if (response.nlmsg_flags & NLM_F_DUMP_INTR)
                    return {EAGAIN, "wiphy dump was interrupted"};
                if (response.nlmsg_type == NLMSG_ERROR) {
                    nlmsgerr error{};
                    if (bytes < sizeof(error))
                        return {EPROTO, "short netlink error response"};
                    std::memcpy(&error, data, sizeof(error));
                    if (error.error)
                        return {-error.error, "kernel rejected the netlink request"};
                    if (ack_only && !dump)
                        return {0, "kernel acknowledged the request"};
                    continue;
                }
                if (response.nlmsg_type == NLMSG_DONE) {
                    int32_t dump_error = 0;
                    if (bytes && bytes < sizeof(dump_error))
                        return {EPROTO, "short netlink dump completion"};
                    if (bytes)
                        std::memcpy(&dump_error, data, sizeof(dump_error));
                    return dump_error ? Result{-dump_error, "kernel rejected the wiphy dump"} :
                                        Result{0, "dump complete"};
                }
                if (response.nlmsg_type == NLMSG_OVERRUN)
                    return {ENOBUFS, "netlink receive overrun"};
                if (response.nlmsg_type != family)
                    continue;
                if (bytes < GENL_HDRLEN || !visit(data + GENL_HDRLEN, bytes - GENL_HDRLEN))
                    return {EPROTO, "invalid generic netlink attributes"};
                if (!dump && !ack_only)
                    return {0, "response received"};
            }
        }
        return {ETIMEDOUT, "generic netlink response timed out"};
    }
private:
    int descriptor_ = -1;
    uint32_t sequence_ = 0;
};

static void append(std::vector<uint8_t> &payload, uint16_t type, const void *value, size_t length)
{
    size_t offset = payload.size();
    nlattr header{static_cast<uint16_t>(NLA_HDRLEN + length), type};
    payload.resize(offset + NLA_ALIGN(header.nla_len), 0);
    std::memcpy(payload.data() + offset, &header, sizeof(header));
    if (length)
        std::memcpy(payload.data() + offset + NLA_HDRLEN, value, length);
}

Result query_wonder_capabilities(WonderCapabilities &capabilities)
{
    NetlinkSocket socket;
    std::vector<uint8_t> payload;
    const char name[] = "nl80211";
    append(payload, CTRL_ATTR_FAMILY_NAME, name, sizeof(name));
    uint16_t family = 0;
    Result result = socket.request(GENL_ID_CTRL, CTRL_CMD_GETFAMILY, false, payload,
        [&](const uint8_t *data, size_t bytes) {
          return parse_netlink_attributes(data, bytes, [&](uint16_t type, const uint8_t *value, size_t length) {
            type &= NLA_TYPE_MASK;
            if (type == CTRL_ATTR_FAMILY_ID) {
                if (length != sizeof(family))
                    return false;
                std::memcpy(&family, value, length);
            }
            return true;
          });
        });
    if (!result || !family)
        return result ? Result{ENOENT, "nl80211 family is unavailable"} : result;
    payload.clear();
    append(payload, NL80211_ATTR_SPLIT_WIPHY_DUMP, nullptr, 0);
    uint32_t wonder = UINT32_MAX;
    result = socket.request(family, NL80211_CMD_GET_WIPHY, true, payload,
        [&](const uint8_t *data, size_t bytes) {
          uint32_t current_wiphy = UINT32_MAX;
          bool named_wonder = false;
          bool valid = parse_netlink_attributes(data, bytes, [&](uint16_t type, const uint8_t *value, size_t length) {
            type &= NLA_TYPE_MASK;
            if (type == NL80211_ATTR_WIPHY) {
                if (length != sizeof(current_wiphy))
                    return false;
                std::memcpy(&current_wiphy, value, length);
            }
            if (type == NL80211_ATTR_WIPHY_NAME && length == sizeof("wonder") &&
                !std::memcmp(value, "wonder", sizeof("wonder")))
                named_wonder = true;
            return true;
          });
          if (named_wonder) {
              if (current_wiphy == UINT32_MAX)
                  return false;
              wonder = current_wiphy;
          }
          return valid;
        });
    if (!result || wonder == UINT32_MAX)
        return result ? Result{ENODEV, "the kernel did not advertise the Xiaomi Wonder PHY"} : result;
    payload.clear();
    append(payload, NL80211_ATTR_WIPHY, &wonder, sizeof(wonder));
    uint32_t vendor = XIAOMI_WONDER_VENDOR;
    uint32_t command = static_cast<uint32_t>(WonderCommand::GetCapabilities);
    append(payload, NL80211_ATTR_VENDOR_ID, &vendor, sizeof(vendor));
    append(payload, NL80211_ATTR_VENDOR_SUBCMD, &command, sizeof(command));
    append(payload, NL80211_ATTR_VENDOR_DATA, nullptr, 0);
    Result parsed{EPROTO, "provider response did not contain vendor data"};
    WonderCapabilities candidate;
    candidate.wiphy = wonder;
    result = socket.request(family, NL80211_CMD_VENDOR, false, payload,
        [&](const uint8_t *data, size_t bytes) {
          bool seen_vendor_data = false;
          return parse_netlink_attributes(data, bytes, [&](uint16_t type, const uint8_t *value, size_t length) {
            type &= NLA_TYPE_MASK;
            if (type == NL80211_ATTR_VENDOR_DATA) {
                if (seen_vendor_data)
                    return false;
                seen_vendor_data = true;
                parsed = parse_wonder_capabilities(value, length, candidate);
            }
            return true;
          });
        });
    if (!result || !parsed)
        return result ? parsed : result;
    capabilities = candidate;
    return {0, "Xiaomi Wonder provider capabilities received"};
}

Result control_wonder_lifecycle(const std::string &action, const std::string &country)
{
    if (action != "prepare" && action != "up" && action != "down" && action != "delete")
        return {EINVAL, "expected prepare, up, down or delete"};
    unsigned stage = 0;
    std::ifstream("/sys/module/wonder/parameters/runtime_stage") >> stage;
    if (stage != 1)
        return {EPERM, "lifecycle helper requires consumer runtime_stage=1"};
    if (action == "prepare" && (country.size() != 2 || country[0] < 'A' || country[0] > 'Z' ||
                               country[1] < 'A' || country[1] > 'Z'))
        return {EINVAL, "provide the device's existing two-letter country code"};
    WonderCapabilities cap;
    Result result = query_wonder_capabilities(cap);
    if (!result)
        return result;
    NetlinkSocket socket;
    std::vector<uint8_t> payload;
    const char family_name[] = "nl80211";
    append(payload, CTRL_ATTR_FAMILY_NAME, family_name, sizeof(family_name));
    uint16_t family = 0;
    result = socket.request(GENL_ID_CTRL, CTRL_CMD_GETFAMILY, false, payload,
        [&](const uint8_t *data, size_t bytes) {
            return parse_netlink_attributes(data, bytes, [&](uint16_t type, const uint8_t *value, size_t length) {
                if ((type & NLA_TYPE_MASK) == CTRL_ATTR_FAMILY_ID) {
                    if (length != sizeof(family)) return false;
                    std::memcpy(&family, value, length);
                }
                return true;
            });
        });
    if (!result || !family)
        return result ? Result{ENOENT, "nl80211 family unavailable"} : result;
    const char name[] = "wonder0";
    uint32_t index = if_nametoindex(name);
    auto attributes_valid = [](const uint8_t *data, size_t bytes) {
        return parse_netlink_attributes(data, bytes, [](uint16_t, const uint8_t *, size_t) { return true; });
    };
    if (action == "prepare") {
        if (index)
            return {EEXIST, "wonder0 already exists; refusing to reuse it"};
        payload.clear();
        uint32_t mode = NL80211_IFTYPE_MONITOR;
        append(payload, NL80211_ATTR_WIPHY, &cap.wiphy, sizeof(cap.wiphy));
        append(payload, NL80211_ATTR_IFNAME, name, sizeof(name));
        append(payload, NL80211_ATTR_IFTYPE, &mode, sizeof(mode));
        result = socket.request(family, NL80211_CMD_NEW_INTERFACE, false, payload, attributes_valid, true);
        if (!result) return result;
        index = if_nametoindex(name);
    }
    if (!index)
        return {ENODEV, "wonder0 does not exist"};
    payload.clear();
    append(payload, NL80211_ATTR_IFINDEX, &index, sizeof(index));
    bool correct_phy = false, monitor = false;
    result = socket.request(family, NL80211_CMD_GET_INTERFACE, false, payload,
        [&](const uint8_t *data, size_t bytes) {
            return parse_netlink_attributes(data, bytes, [&](uint16_t type, const uint8_t *value, size_t length) {
                type &= NLA_TYPE_MASK;
                if (type == NL80211_ATTR_WIPHY || type == NL80211_ATTR_IFTYPE) {
                    uint32_t number;
                    if (length != sizeof(number)) return false;
                    std::memcpy(&number, value, length);
                    if (type == NL80211_ATTR_WIPHY) correct_phy = number == cap.wiphy;
                    else monitor = number == NL80211_IFTYPE_MONITOR;
                }
                return true;
            });
        });
    if (!result || !correct_phy || !monitor)
        return result ? Result{EXDEV, "wonder0 is not the real Wonder monitor interface"} : result;
    if (action == "prepare") {
        auto vendor = [&](WonderCommand command, const std::vector<uint8_t> &data) {
            std::vector<uint8_t> request;
            uint32_t oui = XIAOMI_WONDER_VENDOR, subcommand = static_cast<uint32_t>(command);
            append(request, NL80211_ATTR_IFINDEX, &index, sizeof(index));
            append(request, NL80211_ATTR_VENDOR_ID, &oui, sizeof(oui));
            append(request, NL80211_ATTR_VENDOR_SUBCMD, &subcommand, sizeof(subcommand));
            append(request, NL80211_ATTR_VENDOR_DATA, data.data(), data.size());
            Result reply = socket.request(family, NL80211_CMD_VENDOR, false, request, attributes_valid, true);
            if (!reply) reply.message = "vendor command " + std::to_string(subcommand) + ": " + reply.message;
            return reply;
        };
        std::vector<uint8_t> data;
        uint32_t frequency = 2437, preamble = 1, zero = 0;
        uint16_t width = 0;
        uint8_t one = 1, mcs = 0;
        append(data, 1, &frequency, sizeof(frequency));
        append(data, 2, &width, sizeof(width));
        result = vendor(WonderCommand::SetFrequency, data);
        if (!result) return result;
        data.clear();
        append(data, 1, &preamble, sizeof(preamble));
        append(data, 2, &width, sizeof(width));
        append(data, 3, &zero, sizeof(zero));
        append(data, 4, &one, sizeof(one));
        append(data, 5, &mcs, sizeof(mcs));
        result = vendor(WonderCommand::SetFixedTxRate, data);
        if (!result) return result;
        data.clear();
        std::vector<uint8_t> nested;
        const uint8_t bssid[] = {2, 0, 0, 0, 0, 1};
        append(nested, 1, &one, sizeof(one));
        append(nested, 2, bssid, sizeof(bssid));
        append(data, 1, &zero, sizeof(zero));
        append(data, 2 | NLA_F_NESTED, nested.data(), nested.size());
        result = vendor(WonderCommand::SetFilter, data);
        if (!result) return result;
        data.clear();
        append(data, 1, country.c_str(), country.size() + 1);
        result = vendor(WonderCommand::SetReg, data);
        return result ? Result{0, "monitor created down; four settings cached; no firmware start requested"} : result;
    }
    if (action == "delete")
        return socket.request(family, NL80211_CMD_DEL_INTERFACE, false, payload, attributes_valid, true);
    int fd = ::socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    if (fd < 0) return {errno, "link control socket failed"};
    ifreq link{};
    std::memcpy(link.ifr_name, name, sizeof(name));
    int ret = ioctl(fd, SIOCGIFFLAGS, &link);
    if (!ret) {
        if (action == "up") link.ifr_flags |= IFF_UP;
        else link.ifr_flags &= ~IFF_UP;
        ret = ioctl(fd, SIOCSIFFLAGS, &link);
    }
    int error = errno;
    close(fd);
    return ret ? Result{error, "kernel rejected link transition"} : Result{0, "link transition completed"};
}
}
