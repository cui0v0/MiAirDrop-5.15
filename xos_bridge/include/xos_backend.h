#pragma once
#include "xos_session.h"
#include "exclusive_handoff.h"

namespace miairdrop {
class XiaomiBackend final : public Backend {
public:
    Result load(const char *path);
    void enable_exclusive_handoff(bool recycle = false) { exclusive_handoff_ = true; idle_recycle_ = recycle; }
    Result prepare_start() override;
    Result cancel_prepare() override;
    Result finish_stop() override;
    bool available() override;
    int start(int channel) override;
    bool wait_ready(int timeout_ms) override;
    int stop() override;
    bool stopped() override;
    std::string status() override;
    static bool wonder_ready();
private:
    void *library_ = nullptr;
    int (*start_)(int) = nullptr;
    int (*stop_)() = nullptr;
    const char *(*status_)() = nullptr;
    bool exclusive_handoff_ = false;
    bool exclusive_attempted_ = false;
    bool idle_recycle_ = false;
    unsigned long transport_epoch_ = 0;
    OrdinaryHandoff handoff_;
};
}
