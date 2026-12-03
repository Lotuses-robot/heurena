#include "baseline.hpp"

#include <limits>
#include <stdexcept>
#include <utility>

namespace gt3 {
namespace {

constexpr double control_seconds = 10.0 * step_seconds;
constexpr double dry_grip_fraction = 0.70;
constexpr double wet_road_grip_fraction = 0.68;
constexpr double wet_tire_grip_fraction = 0.58;

double default_grip_fraction(TireCompound compound, const Weather& weather) {
    switch (compound) {
    case TireCompound::dry:
        return weather.effective_wetness() == 0.0 ? dry_grip_fraction : wet_road_grip_fraction;
    case TireCompound::wet: return wet_tire_grip_fraction;
    }
    throw std::invalid_argument("invalid tire compound");
}

std::pair<double, double> offset_limits(const TrackLocation& road, double margin) {
    return {-std::max(0.0, road.right_width - margin), std::max(0.0, road.left_width - margin)};
}

struct LineKnot {
    Vec2 center;
    Vec2 left;
    double min_t;
    double max_t;
};

double line_cost(const std::vector<LineKnot>& knots, const std::vector<double>& offsets, double spacing,
                 std::vector<Vec2>& edges, std::vector<double>& lengths, std::vector<double>* gradient) {
    constexpr double slope_weight = 0.06;
    constexpr double center_weight = 0.002;
    const auto count = knots.size();
    const double inverse_spacing_sq = 1.0 / (spacing * spacing);
    for (std::size_t i = 0; i < count; ++i) {
        const auto next = (i + 1) % count;
        edges[i] = knots[next].center - knots[i].center + knots[next].left * offsets[next] - knots[i].left * offsets[i];
        lengths[i] = norm(edges[i]);
        if (!(lengths[i] > 1e-8)) {
            return std::numeric_limits<double>::infinity();
        }
    }
    if (gradient) {
        std::fill(gradient->begin(), gradient->end(), 0.0);
    }
    double cost = 0.0;
    for (std::size_t i = 0; i < count; ++i) {
        const auto prev = (i + count - 1) % count;
        const auto next = (i + 1) % count;
        const Vec2 a = edges[prev];
        const Vec2 b = edges[i];
        const double turn = std::atan2(cross(a, b), dot(a, b));
        const double span = 0.5 * (lengths[prev] + lengths[i]);
        const double weight = spacing / span;
        const double slope = offsets[next] - offsets[i];
        cost += 0.5 * (weight * turn * turn + inverse_spacing_sq *
                      (slope_weight * slope * slope + center_weight * offsets[i] * offsets[i]));
        if (gradient) {
            const double length_term = 0.25 * weight * turn * turn / span;
            const Vec2 da = left_of(a) * (-weight * turn / dot(a, a)) - a * (length_term / lengths[prev]);
            const Vec2 db = left_of(b) * (weight * turn / dot(b, b)) - b * (length_term / lengths[i]);
            (*gradient)[prev] -= dot(da, knots[prev].left);
            (*gradient)[i] += dot(da - db, knots[i].left) +
                              (center_weight * offsets[i] - slope_weight * slope) * inverse_spacing_sq;
            (*gradient)[next] += dot(db, knots[next].left) + slope_weight * slope * inverse_spacing_sq;
        }
    }
    return cost;
}

constexpr double line_step_factor = 0.08;
constexpr double line_tolerance = 1e-5;
constexpr int line_max_iterations = 20000;
constexpr int line_backtrack_steps = 40;

double offset_dot(const std::vector<double>& a, const std::vector<double>& b) {
    double sum = 0.0;
    for (std::size_t i = 0; i < a.size(); ++i) {
        sum += a[i] * b[i];
    }
    return sum;
}

std::vector<double> minimum_curvature_offsets(const Track& track, double margin, std::size_t count) {
    const double spacing = track.length() / static_cast<double>(count);
    std::vector<LineKnot> knots;
    knots.reserve(count);
    for (std::size_t i = 0; i < count; ++i) {
        const auto road = track.sample(static_cast<double>(i) * spacing);
        const auto [min_t, max_t] = offset_limits(road, margin);
        knots.push_back({xy(road.position), road.left, min_t, max_t});
    }
    std::vector<double> offsets(count, 0.0), candidate(count), gradient(count), next_gradient(count);
    std::vector<double> direction(count), lengths(count);
    std::vector<Vec2> edges(count);
    const double base_gain = line_step_factor * spacing * spacing;
    double cost = line_cost(knots, offsets, spacing, edges, lengths, &gradient);
    for (std::size_t i = 0; i < count; ++i) {
        direction[i] = -gradient[i];
    }
    for (int pass = 0; pass < line_max_iterations; ++pass) {
        const double gg = offset_dot(gradient, gradient);
        if (gg < 1e-14) {
            break;
        }
        if (offset_dot(gradient, direction) >= 0.0) {
            for (std::size_t i = 0; i < count; ++i) {
                direction[i] = -gradient[i];
            }
        }
        double gain = base_gain;
        bool accepted = false;
        for (int attempt = 0; attempt < line_backtrack_steps; ++attempt) {
            for (std::size_t i = 0; i < count; ++i) {
                candidate[i] = std::clamp(offsets[i] + gain * direction[i], knots[i].min_t, knots[i].max_t);
            }
            if (line_cost(knots, candidate, spacing, edges, lengths, nullptr) < cost) {
                accepted = true;
                break;
            }
            gain *= 0.5;
        }
        if (!accepted) {
            break;
        }
        double max_change = 0.0;
        for (std::size_t i = 0; i < count; ++i) {
            max_change = std::max(max_change, std::abs(candidate[i] - offsets[i]));
        }
        offsets.swap(candidate);
        const double next_cost = line_cost(knots, offsets, spacing, edges, lengths, &next_gradient);
        double numerator = 0.0;
        for (std::size_t i = 0; i < count; ++i) {
            numerator += next_gradient[i] * (next_gradient[i] - gradient[i]);
        }
        const double beta = std::max(0.0, numerator / gg);
        for (std::size_t i = 0; i < count; ++i) {
            direction[i] = -next_gradient[i] + beta * direction[i];
        }
        gradient.swap(next_gradient);
        cost = next_cost;
        if (max_change < line_tolerance) {
            break;
        }
    }
    return offsets;
}

double smooth_offset(const std::vector<double>& offsets, double index) {
    const auto count = offsets.size();
    const auto i = static_cast<std::size_t>(index) % count;
    const double f = index - std::floor(index);
    const double g = 1.0 - f;
    return (offsets[(i + count - 1) % count] * g * g * g + offsets[i] * (4.0 - 6.0 * f * f + 3.0 * f * f * f) +
            offsets[(i + 1) % count] * (4.0 - 6.0 * g * g + 3.0 * g * g * g) + offsets[(i + 2) % count] * f * f * f) / 6.0;
}

const AxleTires& tire_parameters(const CarParameters& car, TireCompound compound) {
    switch (compound) {
    case TireCompound::dry: return car.dry_tire;
    case TireCompound::wet: return car.wet_tire;
    }
    throw std::invalid_argument("invalid tire compound");
}

AeroParameters planning_aero(const CarParameters& car, const Tuning& tuning, const Tuning& defaults) {
    const double front_delta = tuning.front_ride_height - defaults.front_ride_height;
    const double rear_delta = tuning.rear_ride_height - defaults.rear_ride_height;
    const double ride = 1.0 - 3.0 * (front_delta + rear_delta);
    const double rake = 4.0 * (rear_delta - front_delta);
    const double wing = tuning.rear_wing - defaults.rear_wing;
    return {car.aero.drag_area + 0.70 * wing, car.aero.front_downforce_area * (ride + rake),
            car.aero.rear_downforce_area * (ride - rake) + 3.0 * wing};
}

struct PathSegment {
    Vec3 tangent;
    double distance;
    double lateral_curvature;
};

struct AccelerationLimits {
    double lateral_demand;
    double tire_limit;
    double coasting;
};

class SpeedPlanner {
public:
    SpeedPlanner(const CarParameters& car, const Tuning& tuning, const Tuning& defaults,
                 const Weather& weather, TireCompound compound)
        : SpeedPlanner(car, tuning, defaults, weather, compound, default_grip_fraction(compound, weather)) {}

    SpeedPlanner(const CarParameters& car, const Tuning& tuning, const Tuning& defaults,
                 const Weather& weather, TireCompound compound, double grip_fraction)
        : car_(car), aero_(planning_aero(car, tuning, defaults)),
          front_tire_(tire_parameters(car, compound).front, weather, tuning.tire_pressure / defaults.tire_pressure),
          rear_tire_(tire_parameters(car, compound).rear, weather, tuning.tire_pressure / defaults.tire_pressure),
          mass_(car.base_mass + tuning.fuel_mass), density_(weather.air_density()), wind_(weather.wind_velocity()),
          grip_fraction_(grip_fraction) {}

    double lateral_speed(const TrackLocation& road, const PathSegment& path, double maximum) const {
        const auto feasible = [&](double speed) {
            const auto limits = acceleration(road, path, speed);
            return std::abs(limits.lateral_demand) <= limits.tire_limit;
        };
        if (feasible(maximum)) {
            return maximum;
        }
        double low = 0.0;
        double high = maximum;
        for (int i = 0; i < 16; ++i) {
            const double mid = 0.5 * (low + high);
            if (feasible(mid)) {
                low = mid;
            } else {
                high = mid;
            }
        }
        return low;
    }

    double accelerate(const TrackLocation& road, const PathSegment& path, double speed) const {
        const auto a = acceleration(road, path, speed);
        return std::min(drive_force(speed) / mass_, residual_grip(a)) + a.coasting;
    }

    double decelerate(const TrackLocation& road, const PathSegment& path, double speed) const {
        const auto a = acceleration(road, path, speed);
        const double brake = car_.brakes.total_torque / (std::max(car_.front.wheel_radius, car_.rear.wheel_radius) * mass_);
        return std::min(brake, residual_grip(a)) - a.coasting;
    }

private:
    static double residual_grip(const AccelerationLimits& a) {
        return std::sqrt(std::max(0.0, a.tire_limit * a.tire_limit - a.lateral_demand * a.lateral_demand));
    }

    double drive_force(double speed) const {
        const auto& powertrain = car_.powertrain;
        const auto& curve = powertrain.torque_curve;
        double best = 0.0;
        for (const double gear : powertrain.ratios) {
            const double ratio = gear * powertrain.final_drive;
            const double omega = std::max(powertrain.launch_speed, speed * ratio / car_.rear.wheel_radius);
            if (omega >= powertrain.redline) {
                continue;
            }
            const auto next = std::upper_bound(curve.begin(), curve.end(), omega,
                                               [](double value, const TorquePoint& point) { return value < point.speed; });
            const auto prev = next - 1;
            const double torque = std::min(mix(prev->torque, next->torque, (omega - prev->speed) / (next->speed - prev->speed)),
                                           powertrain.peak_power / omega);
            best = std::max(best, torque * ratio * powertrain.efficiency / car_.rear.wheel_radius);
        }
        return best * density_ / 1.225;
    }

    AccelerationLimits acceleration(const TrackLocation& road, const PathSegment& path, double speed) const {
        const Vec2 relative_air = xy(path.tangent) * speed - wind_;
        const double dynamic_pressure = 0.5 * density_ * dot(relative_air, relative_air);
        const double gravity_normal = gravity * road.surface_normal.z;
        const double track_speed = speed * dot(path.tangent, road.tangent);
        const double weight = mass_ * (gravity_normal + road.vertical_curvature * track_speed * track_speed);
        const double normal = std::max(0.0, weight + dynamic_pressure * (aero_.front_downforce_area + aero_.rear_downforce_area));
        const double front = std::clamp(weight * car_.front_mass_fraction + dynamic_pressure * aero_.front_downforce_area, 0.0, normal);
        const double rear = normal - front;
        const double tire_limit = grip_fraction_ * 2.0 * (front_tire_.grip_limit(front * 0.5, road.mu) +
                                                         rear_tire_.grip_limit(rear * 0.5, road.mu)) / mass_;
        const double lateral = speed * speed * path.lateral_curvature + gravity * cross(road.surface_normal, path.tangent).z;
        const double drag = 0.5 * density_ * aero_.drag_area * norm(relative_air) * dot(relative_air, xy(path.tangent));
        const double coasting = -gravity * path.tangent.z - car_.rolling_resistance * gravity_normal - drag / mass_;
        return {lateral, tire_limit, coasting};
    }

    const CarParameters& car_;
    const AeroParameters aero_;
    const Tire front_tire_;
    const Tire rear_tire_;
    const double mass_;
    const double density_;
    const Vec2 wind_;
    const double grip_fraction_;
};

}

BaselineDriver::BaselineDriver(const Track& track, const CarParameters& car, const TuningSchema& schema,
                               const Tuning& tuning, TireCompound compound)
    : track_(track), car_(car), spacing_(track.length() / static_cast<double>(track.sample_count())) {
    validate_car_parameters(car_);
    const auto errors = schema.validate(tuning);
    if (!errors.empty()) {
        throw std::invalid_argument("invalid tuning: " + errors.front());
    }
    const double margin = std::max({car_.body_width, car_.front.track_width, car_.rear.track_width}) * 0.5 + 1.1;
    const auto count = track.sample_count();
    const auto knots = std::max<std::size_t>(3, static_cast<std::size_t>(std::ceil(track.length() / 4.0)));
    const auto offsets = minimum_curvature_offsets(track, margin, knots);
    std::vector<TrackLocation> road;
    road.reserve(count);
    line_.reserve(count);
    for (std::size_t i = 0; i < count; ++i) {
        const double s = spacing_ * static_cast<double>(i);
        const auto center = track.sample(s);
        const auto [min_t, max_t] = offset_limits(center, margin);
        const double t = std::clamp(smooth_offset(offsets, s * static_cast<double>(knots) / track.length()), min_t, max_t);
        road.push_back(track.sample(s, t));
        line_.push_back({s, t, 0.0, 0.0});
    }
    const auto span = std::min(static_cast<std::size_t>(std::lround(4.0 / spacing_)), (count - 1) / 2);
    std::vector<PathSegment> path;
    path.reserve(count);
    const SpeedPlanner plan(car_, tuning, schema.defaults(), track.weather(), compound);
    const double speed_cap = car_.powertrain.redline * 0.97 * car_.rear.wheel_radius / gear_ratio(6);
    for (std::size_t i = 0; i < count; ++i) {
        const auto before = road[i].position - road[(i + count - span) % count].position;
        const auto after = road[(i + span) % count].position - road[i].position;
        const double distance = norm(road[(i + 1) % count].position - road[i].position);
        if (!(distance > 1e-8 && norm(xy(before)) > 1e-8 && norm(xy(after)) > 1e-8 && norm(xy(before + after)) > 1e-8)) {
            throw std::invalid_argument("degenerate baseline path");
        }
        const auto tangent = unit(before + after);
        const double curvature = 2.0 * cross(xy(before), xy(after)) * dot(xy(tangent), xy(tangent)) /
                                 (norm(xy(before)) * norm(xy(after)) * norm(xy(before + after)));
        path.push_back({tangent, distance, curvature});
        line_[i].curvature = curvature / norm(xy(tangent));
        line_[i].speed_mps = plan.lateral_speed(road[i], path.back(), speed_cap);
    }
    for (std::size_t j = 0; j < 2 * count; ++j) {
        const auto i = (2 * count - 1 - j) % count;
        const auto next = (i + 1) % count;
        const double v = line_[next].speed_mps;
        const double entry_speed = std::sqrt(std::max(0.0, v * v + 2.0 * path[i].distance * plan.decelerate(road[next], path[next], v)));
        line_[i].speed_mps = std::min(line_[i].speed_mps, entry_speed);
    }
    for (std::size_t j = 0; j < 2 * count; ++j) {
        const auto i = j % count;
        const auto next = (i + 1) % count;
        const double v = line_[i].speed_mps;
        const double exit_speed = std::sqrt(std::max(0.0, v * v + 2.0 * path[i].distance * plan.accelerate(road[i], path[i], v)));
        line_[next].speed_mps = std::min(line_[next].speed_mps, exit_speed);
    }
    for (std::size_t i = 0; i < count; ++i) {
        const auto next = (i + 1) % count;
        estimated_lap_seconds_ += path[i].distance / std::max(2.0, 0.5 * (line_[i].speed_mps + line_[next].speed_mps));
    }
}

BaselinePoint BaselineDriver::target(double s) const {
    if (!std::isfinite(s)) {
        throw std::invalid_argument("non-finite baseline station");
    }
    s = track_.wrap(s);
    const double index = s / spacing_;
    const auto i = std::min(static_cast<std::size_t>(index), line_.size() - 1);
    const auto& a = line_[i];
    const auto& b = line_[(i + 1) % line_.size()];
    const double f = std::clamp(index - static_cast<double>(i), 0.0, 1.0);
    const auto road = track_.sample(s);
    return {s, std::clamp(mix(a.t, b.t, f), -road.right_width, road.left_width),
            std::sqrt(mix(a.speed_mps * a.speed_mps, b.speed_mps * b.speed_mps, f)), mix(a.curvature, b.curvature, f)};
}

Vec3 BaselineDriver::path_position(double s) const {
    const auto point = target(s);
    return track_.sample(point.s, point.t).position;
}

double BaselineDriver::gear_ratio(int gear) const {
    return car_.powertrain.ratios[static_cast<std::size_t>(gear - 1)] * car_.powertrain.final_drive;
}

Spawn BaselineDriver::grid(StartMode mode, std::optional<double> start_speed_mps) const {
    if (mode != StartMode::standing && mode != StartMode::rolling) {
        throw std::invalid_argument("invalid baseline start mode");
    }
    const double approach = mode == StartMode::rolling ? std::min(5.0, track_.length() * 0.1) : 0.02;
    const auto point = target(track_.gates().front() - approach);
    const double speed = start_speed_mps.value_or(mode == StartMode::rolling ? point.speed_mps : 0.0);
    const double redline = car_.powertrain.redline;
    if ((mode == StartMode::rolling && !(speed > 0.0 && speed * gear_ratio(6) / car_.rear.wheel_radius < redline)) ||
        (mode == StartMode::standing && speed != 0.0)) {
        throw std::invalid_argument("invalid start speed (m/s) for start mode or gearbox");
    }
    int gear = 1;
    while (gear < 6 && speed * gear_ratio(gear) / car_.rear.wheel_radius > 0.94 * redline) {
        ++gear;
    }
    const Vec2 tangent = xy(track_.sample(point.s).tangent);
    const Vec2 direction = xy(path_position(point.s + 1.0) - path_position(point.s - 1.0));
    const double yaw = std::atan2(cross(tangent, direction), dot(tangent, direction));
    return {point.s, point.t, yaw, speed, gear};
}

int BaselineDriver::gear_request(const VehicleState& state) const {
    if (state.shift_steps_remaining != 0) {
        return 0;
    }
    const auto& p = car_.powertrain;
    if (state.gear < 6 && state.engine_speed > 0.955 * p.redline && state.vx > 0.90 * p.redline * car_.rear.wheel_radius / gear_ratio(state.gear)) {
        return state.gear + 1;
    }
    if (state.gear > 1 && state.engine_speed < 0.65 * p.redline) {
        const double rear_speed = 0.5 * (state.wheels[2].speed + state.wheels[3].speed);
        if (std::abs(rear_speed) * gear_ratio(state.gear - 1) < 0.87 * p.redline &&
            std::abs(state.vx) * gear_ratio(state.gear - 1) / car_.rear.wheel_radius < 0.87 * p.redline) {
            return state.gear - 1;
        }
    }
    return 0;
}

Control BaselineDriver::control(const VehicleState& state, const TrackLocation& location) {
    const double speed = std::max(0.0, state.vx);
    const double rear_arm = car_.wheelbase * car_.front_mass_fraction;
    const Vec2 heading{std::cos(state.pose.yaw), std::sin(state.pose.yaw)};
    const Vec2 rear = xy(state.pose.position) - heading * rear_arm;
    const double lookahead = std::min(20.0, 4.2 + 0.19 * speed);
    const Vec2 goal = xy(path_position(location.s + lookahead - rear_arm));
    const auto delta = goal - rear;
    const double pursuit = std::atan2(2.0 * car_.wheelbase * dot(delta, left_of(heading)), dot(delta, delta));
    const double desired_yaw_rate = speed * target(location.s + 0.35 * lookahead).curvature;
    const double slip = std::atan2(state.vy, std::max(4.0, speed));
    const double steer = std::clamp((pursuit - 0.25 * (state.yaw_rate - desired_yaw_rate) + 0.24 * slip) / car_.steering_limit,
                                    -1.0, 1.0);
    if (launch_pending_) {
        const auto& p = car_.powertrain;
        const double release_speed = mix(p.idle_speed, p.launch_speed, 0.60);
        if (state.gear == 1 && norm(Vec2{state.vx, state.vy}) < 0.75 && state.engine_speed < release_speed) {
            return {0.85, 1.0, steer, 0};
        }
        launch_pending_ = false;
    }

    const double measured_speed = norm(Vec2{state.vx, state.vy});
    if (previous_speed_) {
        speed_rate_ += 0.15 * ((measured_speed - *previous_speed_) / control_seconds - speed_rate_);
    }
    previous_speed_ = measured_speed;
    const double current = target(location.s).speed_mps;
    const double preview = 1.0 + 0.12 * speed;
    const double target_speed = std::min(current, target(location.s + preview).speed_mps);
    const double feedforward = (target_speed * target_speed - current * current) / (2.0 * preview);
    const double error = target_speed - measured_speed;
    const double demand = feedforward + 2.5 * error + 0.65 * integral_ - 0.13 * speed_rate_;
    const double driven_slip = std::max(state.wheels[2].relaxed_slip.x, state.wheels[3].relaxed_slip.x);
    const double rear_slip_angle = std::atan2(state.vy - rear_arm * state.yaw_rate, std::max(4.0, speed));
    const double launch_pedal = mix(0.85, 0.55, smoothstep(speed / 3.0));
    const double pedal_limit = mix(launch_pedal, 1.0, smoothstep(speed / 48.0));
    const double traction = 1.0 - smoothstep((driven_slip - 0.06) / 0.08);
    const double cornering = 1.0 - smoothstep((std::abs(rear_slip_angle) - 0.035) / 0.055);
    const double throttle_limit = pedal_limit * std::min(traction, cornering);
    if ((demand < 6.0 * throttle_limit || error < 0.0) && (demand > -15.0 || error > 0.0)) {
        integral_ = std::clamp(integral_ + control_seconds * error, -6.0, 6.0);
    }
    return {std::clamp(demand / 6.0, 0.0, throttle_limit), std::clamp(-demand / 15.0, 0.0, 1.0), steer, gear_request(state)};
}

void BaselineDriver::reset() {
    integral_ = 0.0;
    previous_speed_.reset();
    speed_rate_ = 0.0;
    launch_pending_ = true;
}

}
