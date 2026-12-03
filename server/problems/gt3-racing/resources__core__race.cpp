#include "race.hpp"
#include "fingerprint.hpp"

#include <stdexcept>

namespace gt3 {
namespace {

void hash_scenario(Fingerprint& hash, const Weather& weather, const TuningSchema& schema, const Tuning& tuning,
                   TireCompound compound, const RaceOptions& options) {
    hash.integer(static_cast<std::uint64_t>(compound));
    hash.integer(static_cast<std::uint64_t>(options.start));
    hash.integer(options.laps);
    for (const double value : {weather.air_temperature_k, weather.air_pressure_pa, weather.relative_humidity,
                               weather.wind_speed_mps, weather.wind_heading_rad, weather.rain_rate_mps,
                               weather.road_temperature_k, weather.road_wetness, weather.road_mu_scale}) {
        hash.real(value);
    }
    for (const auto& range : schema.ranges()) {
        hash.real(tuning.*(range.member));
    }
}

void hash_step(Fingerprint& hash, const Vehicle& vehicle, Control control) {
    const auto& s = vehicle.state();
    const auto& t = vehicle.telemetry();
    for (const double value : {s.pose.position.x, s.pose.position.y, s.pose.position.z, s.pose.yaw, s.pose.roll,
                               s.pose.pitch, s.vx, s.vy, s.yaw_rate, s.roll, s.roll_rate, s.pitch, s.pitch_rate,
                               s.steer_angle, s.engine_speed, s.fuel_mass, s.contact_acceleration.x,
                               s.contact_acceleration.y, t.location.s, t.location.t, control.throttle, control.brake,
                               control.steer}) {
        hash.real(value);
    }
    for (std::size_t i = 0; i < s.wheels.size(); ++i) {
        const auto& w = s.wheels[i];
        hash.real(w.speed);
        hash.real(w.relaxed_slip.x);
        hash.real(w.relaxed_slip.y);
        hash.real(w.brake_scale);
        hash.integer(static_cast<std::uint64_t>(t.wheels[i].contact.surface));
    }
    hash.integer(s.steps);
    hash.integer(static_cast<std::uint64_t>(s.gear));
    hash.integer(static_cast<std::uint64_t>(s.target_gear));
    hash.integer(static_cast<std::uint64_t>(s.shift_steps_remaining));
    hash.integer(static_cast<std::uint64_t>(control.gear_request));
    hash.integer(t.collided);
}

}

std::string_view race_event_name(RaceEventKind kind) {
    switch (kind) {
    case RaceEventKind::gate: return "gate";
    case RaceEventKind::out_of_bounds: return "out_of_bounds";
    case RaceEventKind::collision: return "collision";
    case RaceEventKind::reset: return "reset";
    case RaceEventKind::fuel_empty: return "fuel_empty";
    case RaceEventKind::timeout: return "timeout";
    }
    throw std::invalid_argument("invalid race event");
}

void LapTimer::advance(const TrackLocation& from, const TrackLocation& to, std::uint64_t step, bool all_wheels_out, bool collided) {
    if (step <= last_step_) {
        throw std::invalid_argument("lap timer requires increasing simulation steps");
    }
    last_step_ = step;
    if (all_wheels_out && !out_) {
        events_.push_back({RaceEventKind::out_of_bounds, step});
    }
    if (collided && !collided_) {
        events_.push_back({RaceEventKind::collision, step});
    }
    out_ = all_wheels_out;
    collided_ = collided;
    const bool incident = all_wheels_out || collided;
    invalid_ = invalid_ || incident;
    for (const auto& crossing : track_.crossings(from, to)) {
        events_.push_back({RaceEventKind::gate, step, crossing.index, crossing.forward});
        if (!crossing.forward) {
            invalid_ = true;
        } else if (crossing.index == 0) {
            if (lap_start_) {
                laps_.push_back({*lap_start_, step, !invalid_ && next_gate_ == track_.gates().size()});
            }
            lap_start_ = step;
            next_gate_ = 1;
            invalid_ = incident;
        } else if (lap_start_) {
            if (crossing.index == next_gate_) {
                ++next_gate_;
            } else {
                invalid_ = true;
            }
        }
    }
}

void LapTimer::record_reset(std::uint64_t step) {
    if (step != last_step_) {
        throw std::invalid_argument("reset must follow its simulation step");
    }
    invalid_ = true;
    events_.push_back({RaceEventKind::reset, step});
}

void LapTimer::record_terminal(RaceEventKind kind, std::uint64_t step) {
    if (kind != RaceEventKind::fuel_empty && kind != RaceEventKind::timeout) {
        throw std::invalid_argument("terminal event must be fuel_empty or timeout");
    }
    if (terminal_recorded_) {
        throw std::invalid_argument("terminal event already recorded");
    }
    if (step < last_step_) {
        throw std::invalid_argument("terminal event precedes the last simulation step");
    }
    terminal_recorded_ = true;
    events_.push_back({kind, step});
}

namespace {

RaceResult run_baseline_impl(const Track& track, const CarParameters& car, const TuningSchema& schema, const Tuning& tuning,
                             TireCompound compound, const RaceOptions& options, const StepObserver& observe,
                             const ControlObserver& observe_control) {
    if (options.laps == 0 || options.laps > 100) {
        throw std::invalid_argument("laps must be in [1, 100]");
    }
    BaselineDriver driver(track, car, schema, tuning, compound);
    Vehicle vehicle(track, car, schema, tuning, compound, driver.grid(options.start, options.start_speed_mps));
    LapTimer timer(track);
    const auto budget = static_cast<std::uint64_t>(std::ceil((30.0 + 3.0 * static_cast<double>(options.laps) *
                                                            driver.estimated_lap_seconds()) / step_seconds));
    Fingerprint hash;
    hash_scenario(hash, track.weather(), schema, tuning, compound, options);
    hash_step(hash, vehicle, {});
    if (observe) {
        observe(vehicle);
    }
    Control control;
    bool recovering = false;
    bool stranded = false;
    while (timer.laps().size() < options.laps && vehicle.state().steps < budget) {
        const auto& state = vehicle.state();
        if (state.fuel_mass == 0.0 && norm(Vec2{state.vx, state.vy}) < 0.5) {
            stranded = true;
            break;
        }
        const auto from = vehicle.telemetry().location;
        if (recovering) {
            control = {0.0, 1.0, 0.0, 0};
        } else if (state.steps % 10 == 0) {
            control = driver.control(state, from);
        }
        if (observe_control) {
            observe_control(vehicle, control);
        }
        vehicle.step(control);
        const auto& telemetry = vehicle.telemetry();
        const bool out = std::all_of(telemetry.wheels.begin(), telemetry.wheels.end(), [](const WheelTelemetry& wheel) {
            return wheel.contact.surface != Surface::road;
        });
        timer.advance(from, telemetry.location, state.steps, out, telemetry.collided);
        hash_step(hash, vehicle, control);
        if (observe) {
            observe(vehicle);
        }
        recovering = recovering || out || telemetry.collided;
        if (recovering && timer.laps().size() < options.laps && vehicle.reset_if_slow()) {
            timer.record_reset(state.steps);
            driver.reset();
            recovering = false;
            control = {};
            hash_step(hash, vehicle, control);
        }
    }
    const bool completed = timer.laps().size() == options.laps;
    if (!completed) {
        timer.record_terminal(stranded ? RaceEventKind::fuel_empty : RaceEventKind::timeout, vehicle.state().steps);
    }
    RaceResult result{timer.laps(), timer.events(), std::nullopt, vehicle.state().steps, 0, completed};
    for (const auto& lap : result.laps) {
        hash.integer(lap.start_step);
        hash.integer(lap.finish_step);
        hash.integer(lap.valid);
        if (lap.valid && (!result.best_valid_lap_seconds || lap.seconds() < *result.best_valid_lap_seconds)) {
            result.best_valid_lap_seconds = lap.seconds();
        }
    }
    for (const auto& event : result.events) {
        hash.integer(static_cast<std::uint64_t>(event.kind));
        hash.integer(event.step);
        hash.integer(event.gate);
        hash.integer(event.forward);
    }
    result.deterministic_hash = hash.value();
    return result;
}

}

RaceResult run_baseline(const Track& track, const CarParameters& car, const TuningSchema& schema, const Tuning& tuning,
                        TireCompound compound, const RaceOptions& options, const StepObserver& observe) {
    return run_baseline_impl(track, car, schema, tuning, compound, options, observe, {});
}

RaceResult run_baseline(const Track& track, const CarParameters& car, const TuningSchema& schema, const Tuning& tuning,
                        TireCompound compound, const RaceOptions& options, const ControlObserver& observe) {
    return run_baseline_impl(track, car, schema, tuning, compound, options, {}, observe);
}

}
