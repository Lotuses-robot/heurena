#pragma once

#include "baseline.hpp"

#include <functional>
#include <string_view>

namespace gt3 {

enum class RaceEventKind { gate, out_of_bounds, collision, reset, fuel_empty, timeout };

std::string_view race_event_name(RaceEventKind kind);

struct RaceEvent {
    RaceEventKind kind;
    std::uint64_t step;
    std::size_t gate = 0;
    bool forward = false;
};

struct TimedLap {
    std::uint64_t start_step;
    std::uint64_t finish_step;
    bool valid;

    double seconds() const { return static_cast<double>(finish_step - start_step) * step_seconds; }
};

class LapTimer {
public:
    explicit LapTimer(const Track& track) : track_(track) {}

    void advance(const TrackLocation& from, const TrackLocation& to, std::uint64_t step, bool all_wheels_out, bool collided);
    void record_reset(std::uint64_t step);
    void record_terminal(RaceEventKind kind, std::uint64_t step);
    const std::vector<TimedLap>& laps() const { return laps_; }
    const std::vector<RaceEvent>& events() const { return events_; }

private:
    const Track& track_;
    std::optional<std::uint64_t> lap_start_;
    std::size_t next_gate_ = 1;
    std::uint64_t last_step_ = 0;
    bool invalid_ = false;
    bool out_ = false;
    bool collided_ = false;
    bool terminal_recorded_ = false;
    std::vector<TimedLap> laps_;
    std::vector<RaceEvent> events_;
};

struct RaceOptions {
    std::size_t laps = 3;
    StartMode start = StartMode::standing;
    std::optional<double> start_speed_mps;
};

struct RaceResult {
    std::vector<TimedLap> laps;
    std::vector<RaceEvent> events;
    std::optional<double> best_valid_lap_seconds;
    std::uint64_t steps;
    std::uint64_t deterministic_hash;
    bool completed;
};

using StepObserver = std::function<void(const Vehicle&)>;
using ControlObserver = std::function<void(const Vehicle&, Control)>;

RaceResult run_baseline(const Track& track, const CarParameters& car, const TuningSchema& schema, const Tuning& tuning,
                        TireCompound compound, const RaceOptions& options, const StepObserver& observe = {});
RaceResult run_baseline(const Track& track, const CarParameters& car, const TuningSchema& schema, const Tuning& tuning,
                        TireCompound compound, const RaceOptions& options, const ControlObserver& observe);

}
