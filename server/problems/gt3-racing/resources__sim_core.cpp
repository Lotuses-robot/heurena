#include "core/config.cpp"
#include "core/tire.cpp"
#include "core/track.cpp"
#include "core/vehicle.cpp"
#include "core/baseline.cpp"
#include "core/race.cpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <iostream>
#include <limits>
#include <locale>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <vector>

namespace {

using namespace gt3;

constexpr std::uint64_t substeps = 10;
constexpr double tuning_unit = 1000000.0;
constexpr std::size_t preview_count = 30;
constexpr double preview_step_m = 10.0;
constexpr double preview_half_window_m = 5.0;

struct Observation {
    std::uint64_t tick = 0;
    std::uint64_t sim_ms = 0;
    std::size_t lap = 0;
    int status = 0;
    long long x_mm = 0;
    long long y_mm = 0;
    long long yaw_mrad = 0;
    long long vx_mmps = 0;
    long long vy_mmps = 0;
    long long yaw_rate_mradps = 0;
    long long steer_mrad = 0;
    int gear = 0;
    int target_gear = 0;
    long long engine_mradps = 0;
    long long fuel_g = 0;
    long long s_mm = 0;
    long long t_mm = 0;
    long long heading_error_mrad = 0;
    long long curvature_1e6 = 0;
    std::array<long long, preview_count> preview_1e6{};
    int surface = 0;
    long long left_width_mm = 0;
    long long right_width_mm = 0;
    long long left_shoulder_mm = 0;
    long long right_shoulder_mm = 0;
    std::array<long long, 4> load_n{};
    std::array<long long, 4> slip_x_1e4{};
    std::array<long long, 4> slip_y_mrad{};
    long long last_lap_ms = 0;
    long long best_lap_ms = 0;
    int last_lap_valid = 0;
    int out_of_bounds = 0;
    int collided = 0;
    int reset = 0;
};

std::vector<long long> parse_numbers(const std::string& line, std::string_view command, std::size_t count) {
    std::istringstream stream(line);
    stream.imbue(std::locale::classic());
    std::string head;
    if (!(stream >> head) || head != command) {
        throw std::runtime_error("expected command " + std::string(command));
    }
    std::vector<long long> values;
    values.reserve(count);
    long long value = 0;
    while (stream >> value) {
        values.push_back(value);
    }
    if (!stream.eof() || values.size() != count) {
        throw std::runtime_error("malformed command " + std::string(command));
    }
    return values;
}

long long scaled(double value, double scale) {
    const double product = value * scale;
    if (!std::isfinite(product) || product <= -9.0e18 || product >= 9.0e18) {
        throw std::runtime_error("observation value out of range");
    }
    return std::llround(product);
}

Weather weather_from(const std::vector<long long>& values) {
    Weather weather;
    weather.air_temperature_k = static_cast<double>(values[0]) / 1000.0;
    weather.air_pressure_pa = static_cast<double>(values[1]);
    weather.relative_humidity = static_cast<double>(values[2]) / 1000000.0;
    weather.wind_speed_mps = static_cast<double>(values[3]) / 1000000.0;
    weather.wind_heading_rad = static_cast<double>(values[4]) / 1000.0;
    weather.rain_rate_mps = static_cast<double>(values[5]) / 1000000000.0;
    weather.road_temperature_k = static_cast<double>(values[6]) / 1000.0;
    weather.road_wetness = static_cast<double>(values[7]) / 1000000.0;
    weather.road_mu_scale = static_cast<double>(values[8]) / 1000000.0;
    weather.validate();
    return weather;
}

std::string render(const Observation& observation) {
    std::ostringstream out;
    out.imbue(std::locale::classic());
    out << observation.tick << ' ' << observation.sim_ms << ' ' << observation.lap << ' ' << observation.status
        << ' ' << observation.x_mm << ' ' << observation.y_mm << ' ' << observation.yaw_mrad
        << ' ' << observation.vx_mmps << ' ' << observation.vy_mmps << ' ' << observation.yaw_rate_mradps
        << ' ' << observation.steer_mrad << ' ' << observation.gear << ' ' << observation.target_gear
        << ' ' << observation.engine_mradps << ' ' << observation.fuel_g << ' ' << observation.s_mm
        << ' ' << observation.t_mm << ' ' << observation.heading_error_mrad << ' ' << observation.curvature_1e6;
    for (const auto value : observation.preview_1e6) {
        out << ' ' << value;
    }
    out << ' ' << observation.surface << ' ' << observation.left_width_mm << ' ' << observation.right_width_mm
        << ' ' << observation.left_shoulder_mm << ' ' << observation.right_shoulder_mm;
    for (const auto value : observation.load_n) {
        out << ' ' << value;
    }
    for (const auto value : observation.slip_x_1e4) {
        out << ' ' << value;
    }
    for (const auto value : observation.slip_y_mrad) {
        out << ' ' << value;
    }
    out << ' ' << observation.last_lap_ms << ' ' << observation.best_lap_ms << ' ' << observation.last_lap_valid
        << ' ' << observation.out_of_bounds << ' ' << observation.collided << ' ' << observation.reset;
    return out.str();
}

void emit(std::string_view prefix, const Observation& observation) {
    std::cout << prefix << ' ' << render(observation) << '\n';
    std::cout.flush();
}

class Session {
public:
    Session(std::filesystem::path track_path, std::filesystem::path car_path, std::filesystem::path schema_path)
        : track_path_(std::move(track_path)), car_(load_car_parameters(car_path)), schema_(load_tuning_schema(schema_path)) {}

    void scenario(const std::vector<long long>& values) {
        weather_ = weather_from(values);
        track_ = std::make_unique<Track>(load_track_definition(track_path_), weather_);
        std::cout << "INFO " << scaled(track_->length(), 1000.0) << ' ' << track_->sample_count() << ' '
                  << track_->gates().size();
        for (const auto gate : track_->gates()) {
            std::cout << ' ' << scaled(gate, 1000.0);
        }
        std::cout << '\n';
        std::cout.flush();
    }

    void start(const std::vector<long long>& values) {
        if (!track_) {
            throw std::runtime_error("scenario is not initialized");
        }
        if (vehicle_) {
            throw std::runtime_error("race is already started");
        }
        const auto compound_value = values[0];
        if (compound_value != 0 && compound_value != 1) {
            throw std::runtime_error("invalid tire compound");
        }
        const auto compound = compound_value == 0 ? TireCompound::dry : TireCompound::wet;
        Tuning tuning = schema_.defaults();
        const auto& ranges = schema_.ranges();
        for (std::size_t i = 0; i < ranges.size(); ++i) {
            tuning.*(ranges[i].member) = static_cast<double>(values[1 + i]) / tuning_unit;
        }
        const auto errors = schema_.validate(tuning);
        if (!errors.empty()) {
            throw std::runtime_error("invalid tuning: " + errors.front());
        }
        const auto laps = values[11];
        const auto start_mode = values[12];
        const auto speed_mmps = values[13];
        const auto max_ticks = values[14];
        if (laps < 1 || laps > 100) {
            throw std::runtime_error("invalid lap count");
        }
        if (start_mode != 0 && start_mode != 1) {
            throw std::runtime_error("invalid start mode");
        }
        if (speed_mmps < 0 || (start_mode == 1 && speed_mmps == 0)) {
            throw std::runtime_error("invalid start speed");
        }
        if (max_ticks < 1) {
            throw std::runtime_error("invalid tick budget");
        }
        laps_target_ = static_cast<std::size_t>(laps);
        max_ticks_ = static_cast<std::uint64_t>(max_ticks);
        const double speed = static_cast<double>(speed_mmps) / 1000.0;
        int gear = 1;
        while (gear < 6 && speed * car_.powertrain.ratios[static_cast<std::size_t>(gear - 1)] *
                                   car_.powertrain.final_drive / car_.rear.wheel_radius >
                               0.94 * car_.powertrain.redline) {
            ++gear;
        }
        const double approach = start_mode == 0 ? 0.02 : 5.0;
        const double start_s = track_->wrap(track_->gates().front() - approach);
        vehicle_ = std::make_unique<Vehicle>(*track_, car_, schema_, tuning, compound,
                                             Spawn{start_s, 0.0, 0.0, speed, gear});
        timer_ = std::make_unique<LapTimer>(*track_);
        emit("READY", observation());
    }

    void step(const std::vector<long long>& values) {
        if (!vehicle_) {
            throw std::runtime_error("race is not started");
        }
        const auto throttle = values[0];
        const auto brake = values[1];
        const auto steer = values[2];
        const auto gear = values[3];
        if (throttle < 0 || throttle > 1000 || brake < 0 || brake > 1000 || steer < -1000 || steer > 1000 ||
            gear < 0 || gear > 6) {
            throw std::runtime_error("invalid control");
        }
        if (finished_ || timed_out_) {
            emit("STATE", observation());
            return;
        }
        const Control control{static_cast<double>(throttle) / 1000.0, static_cast<double>(brake) / 1000.0,
                              static_cast<double>(steer) / 1000.0, static_cast<int>(gear)};
        last_out_ = false;
        last_collided_ = false;
        last_reset_ = false;
        for (int i = 0; i < static_cast<int>(substeps) && !finished_ && !timed_out_; ++i) {
            const auto from = vehicle_->telemetry().location;
            vehicle_->step(control);
            const auto& telemetry = vehicle_->telemetry();
            const bool out = std::all_of(telemetry.wheels.begin(), telemetry.wheels.end(),
                                         [](const WheelTelemetry& wheel) { return wheel.contact.surface != Surface::road; });
            timer_->advance(from, telemetry.location, vehicle_->state().steps, out, telemetry.collided);
            last_out_ = out;
            last_collided_ = telemetry.collided;
            if (out || telemetry.collided) {
                recovering_ = true;
            }
            if (recovering_ && vehicle_->reset_if_slow()) {
                timer_->record_reset(vehicle_->state().steps);
                recovering_ = false;
                last_reset_ = true;
            }
            if (vehicle_->state().fuel_mass == 0.0 &&
                norm(Vec2{vehicle_->state().vx, vehicle_->state().vy}) < 0.5) {
                stranded_ = true;
                timed_out_ = true;
            }
            if (timer_->laps().size() >= laps_target_) {
                finished_ = true;
            }
        }
        ++tick_;
        if (tick_ >= max_ticks_) {
            timed_out_ = true;
        }
        if (timed_out_ && !finished_) {
            timer_->record_terminal(stranded_ ? RaceEventKind::fuel_empty : RaceEventKind::timeout,
                                    vehicle_->state().steps);
        }
        emit("STATE", observation());
    }

    void finish() const {
        if (timer_) {
            for (const auto& event : timer_->events()) {
                std::cout << "EVENT " << race_event_name(event.kind) << ' ' << event.step << ' ' << event.gate << ' '
                          << event.forward << '\n';
            }
            for (std::size_t i = 0; i < timer_->laps().size(); ++i) {
                const auto& lap = timer_->laps()[i];
                std::cout << "LAP " << i + 1 << ' ' << lap.start_step << ' ' << lap.finish_step << ' ' << lap.valid
                          << '\n';
            }
        }
        std::size_t valid = 0;
        long long best = 0;
        if (timer_) {
            for (const auto& lap : timer_->laps()) {
                if (lap.valid) {
                    ++valid;
                    const auto milliseconds = scaled(lap.seconds(), 1000.0);
                    if (best == 0 || milliseconds < best) {
                        best = milliseconds;
                    }
                }
            }
        }
        const auto steps = vehicle_ ? vehicle_->state().steps : 0;
        const auto laps = timer_ ? timer_->laps().size() : 0;
        std::cout << "SUMMARY " << steps << ' ' << laps << ' ' << valid << ' ' << best << ' ' << (finished_ ? 1 : 0)
                  << '\n';
        std::cout.flush();
    }

private:
    Observation observation() const {
        Observation result;
        const auto& state = vehicle_->state();
        const auto& telemetry = vehicle_->telemetry();
        const auto& location = telemetry.location;
        result.tick = tick_;
        result.sim_ms = tick_ * substeps;
        result.lap = timer_->laps().size();
        result.status = finished_ ? 1 : timed_out_ ? 2 : 0;
        result.x_mm = scaled(state.pose.position.x, 1000.0);
        result.y_mm = scaled(state.pose.position.y, 1000.0);
        result.yaw_mrad = scaled(state.pose.yaw, 1000.0);
        result.vx_mmps = scaled(state.vx, 1000.0);
        result.vy_mmps = scaled(state.vy, 1000.0);
        result.yaw_rate_mradps = scaled(state.yaw_rate, 1000.0);
        result.steer_mrad = scaled(state.steer_angle, 1000.0);
        result.gear = state.gear;
        result.target_gear = state.target_gear;
        result.engine_mradps = scaled(state.engine_speed, 1000.0);
        result.fuel_g = scaled(state.fuel_mass, 1000.0);
        result.s_mm = scaled(location.s, 1000.0);
        result.t_mm = scaled(location.t, 1000.0);
        result.heading_error_mrad = scaled(
            std::remainder(state.pose.yaw - std::atan2(location.tangent.y, location.tangent.x), 2.0 * pi), 1000.0);
        result.curvature_1e6 = scaled(location.curvature, 1000000.0);
        for (std::size_t i = 0; i < preview_count; ++i) {
            const double distance = static_cast<double>(i + 1) * preview_step_m;
            double extreme = 0.0;
            for (double offset = distance - preview_half_window_m;
                 offset <= distance + preview_half_window_m + 1e-9; offset += 1.0) {
                const double curvature = track_->sample(location.s + offset).curvature;
                if (std::abs(curvature) > std::abs(extreme)) {
                    extreme = curvature;
                }
            }
            result.preview_1e6[i] = scaled(extreme, 1000000.0);
        }
        result.surface = static_cast<int>(location.surface);
        result.left_width_mm = scaled(location.left_width, 1000.0);
        result.right_width_mm = scaled(location.right_width, 1000.0);
        result.left_shoulder_mm = scaled(location.left_shoulder, 1000.0);
        result.right_shoulder_mm = scaled(location.right_shoulder, 1000.0);
        for (std::size_t i = 0; i < telemetry.wheels.size(); ++i) {
            result.load_n[i] = scaled(telemetry.wheels[i].normal_load, 1.0);
            result.slip_x_1e4[i] = scaled(telemetry.wheels[i].slip.x, 10000.0);
            result.slip_y_mrad[i] = scaled(telemetry.wheels[i].slip.y, 1000.0);
        }
        if (!timer_->laps().empty()) {
            const auto& last = timer_->laps().back();
            result.last_lap_ms = scaled(last.seconds(), 1000.0);
            result.last_lap_valid = last.valid ? 1 : 0;
        }
        result.best_lap_ms = best_lap_ms();
        result.out_of_bounds = last_out_ ? 1 : 0;
        result.collided = last_collided_ ? 1 : 0;
        result.reset = last_reset_ ? 1 : 0;
        return result;
    }

    long long best_lap_ms() const {
        long long best = 0;
        for (const auto& lap : timer_->laps()) {
            if (lap.valid) {
                const auto milliseconds = scaled(lap.seconds(), 1000.0);
                if (best == 0 || milliseconds < best) {
                    best = milliseconds;
                }
            }
        }
        return best;
    }

    std::filesystem::path track_path_;
    CarParameters car_;
    TuningSchema schema_;
    Weather weather_;
    std::unique_ptr<Track> track_;
    std::unique_ptr<Vehicle> vehicle_;
    std::unique_ptr<LapTimer> timer_;
    std::size_t laps_target_ = 0;
    std::uint64_t tick_ = 0;
    std::uint64_t max_ticks_ = 0;
    bool finished_ = false;
    bool timed_out_ = false;
    bool stranded_ = false;
    bool recovering_ = false;
    bool last_out_ = false;
    bool last_collided_ = false;
    bool last_reset_ = false;
};

void run(const std::filesystem::path& track_path, const std::filesystem::path& car_path,
         const std::filesystem::path& schema_path) {
    Session session(track_path, car_path, schema_path);
    std::string line;
    while (std::getline(std::cin, line)) {
        if (line.empty()) {
            continue;
        }
        const auto command = line.substr(0, line.find(' '));
        if (command == "SCENARIO") {
            session.scenario(parse_numbers(line, command, 9));
        } else if (command == "START") {
            session.start(parse_numbers(line, command, 15));
        } else if (command == "STEP") {
            session.step(parse_numbers(line, command, 4));
        } else if (command == "END") {
            session.finish();
            return;
        } else if (command == "EXIT") {
            return;
        } else {
            throw std::runtime_error("unknown command: " + command);
        }
    }
}

}

int main(int argc, char* argv[]) {
    if (argc != 4) {
        std::cerr << "usage: sim_core TRACK CAR SCHEMA\n";
        return 2;
    }
    try {
        run(argv[1], argv[2], argv[3]);
        return 0;
    } catch (const std::exception& error) {
        std::cout << "ERROR " << error.what() << '\n';
        std::cout.flush();
        return 1;
    }
}
