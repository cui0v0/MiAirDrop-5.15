#pragma once
#include <cstdint>
#include <mutex>
#include <string>

namespace miairdrop {
struct Result {
    int error;
    std::string message;
    explicit operator bool() const { return error == 0; }
};

class Backend {
public:
    virtual ~Backend() = default;
    virtual Result prepare_start() { return {0, "no preparation required"}; }
    virtual Result cancel_prepare() { return {0, "no preparation to cancel"}; }
    virtual Result finish_stop() { return {0, "native stop complete"}; }
    virtual bool available() = 0;
    virtual int start(int channel) = 0;
    virtual bool wait_ready(int timeout_ms) = 0;
    virtual int stop() = 0;
    virtual bool stopped() = 0;
    virtual std::string status() = 0;
};

class Session {
public:
    explicit Session(Backend &backend) : backend_(backend) {}
    Result start(uint64_t owner, int channel);
    Result stop();
    Result client_died(uint64_t owner);
    std::string status();
    bool owns_resources();
private:
    enum class Phase { Idle, Starting, Running, Quarantined };
    Result stop_locked();
    Backend &backend_;
    std::mutex mutex_;
    Phase phase_ = Phase::Idle;
    uint64_t owner_ = 0;
    int channel_ = 0;
    int last_error_ = 0;
};
}
