#pragma once
#include "xos_session.h"
#include <array>
#include <cerrno>

namespace miairdrop {
class HandoffIo {
public:
    virtual ~HandoffIo() = default;
    virtual bool allowed() = 0;
    virtual Result flags(const char *name, bool &exists, bool &up) = 0;
    virtual Result set_up(const char *name, bool up) = 0;
    virtual Result ready() = 0;
};

struct OrdinaryHandoff {
    struct State { const char *name; bool exists = false; bool up = false; };
    std::array<State, 3> before{{{"p2p0"}, {"wifi-aware0"}, {"wlan0"}}};
    bool valid = false;
};

inline Result wifi_framework_state(const std::string &output, bool &enabled)
{
    const std::string first = output.substr(0, output.find('\n'));
    if (first == "Wifi is enabled") enabled = true;
    else if (first == "Wifi is disabled") enabled = false;
    else return {EIO, "current Wi-Fi framework state is unconfirmed"};
    return {0, "current Wi-Fi framework state read"};
}

// Restore WLAN first so ordinary VDEVs are recreated in their native order.
// Only call after confirmed native release/transport retirement, or before any
// native start. User-disabled Wi-Fi cancels our recovery responsibility.
inline Result restore_exclusive_handoff(HandoffIo &io, OrdinaryHandoff &saved, bool wifi_enabled)
{
    if (!saved.valid) return {0, "no ordinary interface handoff to restore"};
    if (wifi_enabled) {
        for (unsigned index : {2U, 0U, 1U}) {
            const auto &state = saved.before[index];
            if (!state.exists) continue;
            bool exists = false, up = false;
            Result result = io.flags(state.name, exists, up);
            if (!result) return result;
            if (!exists) return {ENODEV, "ordinary interface disappeared before restoration"};
            if (up != state.up) {
                result = io.set_up(state.name, state.up);
                if (!result) return result;
            }
        }
    }
    saved.valid = false;
    return {0, wifi_enabled ? "ordinary interface state restored" : "Wi-Fi disabled by user; interfaces left down"};
}

// Opt-in exclusive handoff. Only ordinary interfaces are changed here; the
// caller has not started native XOS yet. Keep exact original flags for recovery.
inline Result prepare_exclusive_handoff(HandoffIo &io, OrdinaryHandoff *saved = nullptr)
{
    if (saved && saved->valid)
        return {EBUSY, "previous ordinary interface handoff is unresolved"};
    if (!io.allowed())
        return {EPERM, "exclusive handoff is not authorized by the active runtime gates"};
    OrdinaryHandoff snapshot;
    auto &before = snapshot.before;
    for (auto &state : before) {
        Result result = io.flags(state.name, state.exists, state.up);
        if (!result) return result;
    }
    if (!before[2].exists)
        return {ENODEV, "ordinary WLAN interface is absent"};
    snapshot.valid = true;
    if (saved) *saved = snapshot;
    auto rollback = [&](Result failure) {
        bool restored = true;
        for (const auto &state : before) {
            if (!state.exists) continue;
            bool exists = false, up = false;
            Result result = io.flags(state.name, exists, up);
            if (!result || !exists || (up != state.up && !io.set_up(state.name, state.up)))
                restored = false;
        }
        if (restored && saved) saved->valid = false;
        return restored ? failure : Result{EIO, failure.message + "; ordinary interface rollback is unresolved"};
    };
    if (!before[2].up) {
        Result result = io.set_up("wlan0", true);
        if (!result) return rollback(result);
    }
    Result result = io.ready();
    if (!result) return rollback(result);
    // Park WLAN last, so native startup follows before the PSOC idle timeout.
    for (const auto &state : before) {
        if (!state.exists) continue;
        bool exists = false, up = false;
        result = io.flags(state.name, exists, up);
        if (!result || !exists) return rollback({ENODEV, "ordinary interface changed during handoff"});
        if (up) {
            result = io.set_up(state.name, false);
            if (!result) return rollback(result);
        }
    }
    return {0, "ordinary interfaces parked for the exclusive XOS trial"};
}
}
