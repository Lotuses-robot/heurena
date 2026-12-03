#include "vehicle.hpp"

#include <stdexcept>

namespace gt3 {
namespace {

struct Frame {
    Vec3 forward;
    Vec3 left;

    Vec2 world(Vec2 v) const { return xy(forward) * v.x + xy(left) * v.y; }
    Vec2 body(Vec2 v) const { return {dot(v, xy(forward)), dot(v, xy(left))}; }
};

Frame road_frame(double yaw, Vec3 normal) {
    const Vec2 heading{std::cos(yaw), std::sin(yaw)};
    const Vec3 f = unit(Vec3{heading.x, heading.y, -dot(heading, xy(normal)) / normal.z});
    return {f, cross(normal, f)};
}

Vec2 rotate(Vec2 v, double angle) {
    const double c = std::cos(angle);
    const double s = std::sin(angle);
    return {v.x * c - v.y * s, v.x * s + v.y * c};
}

const AxleTires& select_tire(const CarParameters& car, TireCompound compound) {
    switch (compound) {
    case TireCompound::dry: return car.dry_tire;
    case TireCompound::wet: return car.wet_tire;
    }
    throw std::invalid_argument("invalid tire compound");
}

Tuning checked_tuning(const TuningSchema& schema, const Tuning& tuning) {
    const auto errors = schema.validate(tuning);
    if (!errors.empty()) {
        throw std::invalid_argument("invalid tuning: " + errors.front());
    }
    return tuning;
}

double engine_torque(const PowertrainParameters& p, double speed) {
    const auto next = std::upper_bound(p.torque_curve.begin(), p.torque_curve.end(), speed,
                                       [](double omega, const auto& point) { return omega < point.speed; });
    if (next == p.torque_curve.begin()) {
        return next->torque;
    }
    if (next == p.torque_curve.end()) {
        return p.torque_curve.back().torque;
    }
    const auto prev = next - 1;
    return mix(prev->torque, next->torque, (speed - prev->speed) / (next->speed - prev->speed));
}

double brake_wheel(double free_speed, double brake_angle_speed) {
    return std::copysign(std::max(0.0, std::abs(free_speed) - brake_angle_speed), free_speed);
}

void axis_step(double moment, double stiffness, double damping, double inertia, double& angle, double& rate) {
    rate += step_seconds * (moment - stiffness * angle - damping * rate) / inertia;
    angle += step_seconds * rate;
}

}

Vehicle::Vehicle(const Track& track, const CarParameters& car, const TuningSchema& schema, const Tuning& tuning,
                 TireCompound compound, const Spawn& spawn)
    : track_(track), car_(car), tuning_(checked_tuning(schema, tuning)), compound_(compound),
      front_tire_(select_tire(car_, compound_).front, track.weather(), tuning_.tire_pressure / schema.defaults().tire_pressure),
      rear_tire_(select_tire(car_, compound_).rear, track.weather(), tuning_.tire_pressure / schema.defaults().tire_pressure),
      air_density_(track.weather().air_density()), wind_(track.weather().wind_velocity()) {
    const auto defaults = schema.defaults();
    const double front_arm = car_.wheelbase * (1.0 - car_.front_mass_fraction);
    const double rear_arm = car_.wheelbase * car_.front_mass_fraction;
    const double front_delta = tuning_.front_ride_height - defaults.front_ride_height;
    const double rear_delta = tuning_.rear_ride_height - defaults.rear_ride_height;
    const double ride_effect = 1.0 - 3.0 * (front_delta + rear_delta);
    const double rake_effect = 4.0 * (rear_delta - front_delta);
    const double wing = tuning_.rear_wing - defaults.rear_wing;
    car_.cg_height += mix(rear_delta, front_delta, car_.front_mass_fraction);
    car_.aero.drag_area += 0.70 * wing;
    car_.aero.front_downforce_area *= ride_effect + rake_effect;
    car_.aero.rear_downforce_area = car_.aero.rear_downforce_area * (ride_effect - rake_effect) + 3.0 * wing;
    car_.front.spring_rate *= tuning_.spring_scale;
    car_.rear.spring_rate *= tuning_.spring_scale;
    car_.front.anti_roll_stiffness *= tuning_.front_anti_roll_scale;
    car_.rear.anti_roll_stiffness *= tuning_.rear_anti_roll_scale;
    car_.powertrain.differential_preload *= tuning_.differential_scale;
    car_.powertrain.differential_ramp *= tuning_.differential_scale;
    car_.powertrain.differential_viscosity *= tuning_.differential_scale;
    validate_car_parameters(car_);

    wheel_offsets_ = {{{front_arm, car_.front.track_width * 0.5}, {front_arm, -car_.front.track_width * 0.5},
                       {-rear_arm, car_.rear.track_width * 0.5}, {-rear_arm, -car_.rear.track_width * 0.5}}};
    const double half_width = car_.body_width * 0.5;
    const double nose = front_arm + car_.front_overhang;
    const double tail = -rear_arm - car_.rear_overhang;
    body_corners_ = {{{nose, half_width}, {nose, -half_width}, {tail, half_width}, {tail, -half_width}}};

    const auto roll_stiffness = [](const AxleParameters& axle) {
        return axle.spring_rate * axle.track_width * axle.track_width * 0.5 + axle.anti_roll_stiffness;
    };
    front_roll_stiffness_ = roll_stiffness(car_.front);
    rear_roll_stiffness_ = roll_stiffness(car_.rear);
    pitch_stiffness_ = 2.0 * (car_.front.spring_rate * front_arm * front_arm + car_.rear.spring_rate * rear_arm * rear_arm);
    roll_damping_ = 1.6 * std::sqrt(car_.roll_inertia * (front_roll_stiffness_ + rear_roll_stiffness_));
    pitch_damping_ = 1.6 * std::sqrt(car_.pitch_inertia * pitch_stiffness_);

    state_.fuel_mass = tuning_.fuel_mass;
    place(spawn);
}

void Vehicle::place(const Spawn& spawn) {
    if (!std::isfinite(spawn.yaw_offset) || !std::isfinite(spawn.speed) || spawn.speed < 0.0 ||
        spawn.gear < 1 || spawn.gear > static_cast<int>(car_.powertrain.ratios.size())) {
        throw std::invalid_argument("invalid vehicle spawn");
    }
    const auto location = track_.sample(spawn.s, spawn.t);
    if (location.surface == Surface::beyond_barrier) {
        throw std::invalid_argument("vehicle spawn is beyond the barrier");
    }
    const auto steps = state_.steps;
    const auto fuel = state_.fuel_mass;
    state_ = {};
    state_.steps = steps;
    state_.fuel_mass = fuel;
    state_.pose.position = location.position;
    state_.pose.yaw = std::remainder(std::atan2(location.tangent.y, location.tangent.x) + spawn.yaw_offset, 2.0 * pi);
    state_.vx = spawn.speed;
    state_.gear = spawn.gear;
    state_.target_gear = spawn.gear;
    for (std::size_t i = 0; i < state_.wheels.size(); ++i) {
        state_.wheels[i].speed = spawn.speed / (i < 2 ? car_.front.wheel_radius : car_.rear.wheel_radius);
    }
    const auto& p = car_.powertrain;
    const double shaft = input_shaft_speed(gear_ratio(spawn.gear));
    state_.engine_speed = std::max(fuel > 0.0 ? p.idle_speed : 0.0, shaft);
    telemetry_ = {};
    telemetry_.mass = car_.base_mass + fuel;
    update_pose(location);
    const auto frame = road_frame(state_.pose.yaw, location.surface_normal);
    const auto loads = normal_loads(frame.forward * state_.vx);
    for (std::size_t i = 0; i < state_.wheels.size(); ++i) {
        const auto contact = track_.project(xy(state_.pose.position) + frame.world(wheel_offsets_[i]), location.s);
        telemetry_.wheels[i] = {contact, {}, {}, loads[i], 0.0, 0.0, 0.0};
    }
}

void Vehicle::update_pose(const TrackLocation& location) {
    telemetry_.location = location;
    const auto n = location.surface_normal;
    const auto f = road_frame(state_.pose.yaw, n).forward;
    const Vec2 heading{std::cos(state_.pose.yaw), std::sin(state_.pose.yaw)};
    const double road_pitch = -std::asin(f.z);
    const double road_roll = std::atan(-dot(left_of(heading), xy(n)) / n.z * std::cos(road_pitch));
    state_.pose.position.z = location.position.z + car_.cg_height;
    state_.pose.roll = road_roll + state_.roll;
    state_.pose.pitch = road_pitch + state_.pitch;
}

std::array<double, 4> Vehicle::normal_loads(Vec3 velocity) const {
    const auto& location = telemetry_.location;
    const double forward_speed = dot(velocity, location.tangent);
    const double normal_acceleration = gravity * location.surface_normal.z +
                                       location.vertical_curvature * forward_speed * forward_speed;
    const double weight = telemetry_.mass * normal_acceleration;
    const double total = std::max(0.0, weight + telemetry_.front_downforce + telemetry_.rear_downforce);
    const double longitudinal = telemetry_.mass * state_.contact_acceleration.x * car_.cg_height / car_.wheelbase;
    const double front = std::clamp(weight * car_.front_mass_fraction + telemetry_.front_downforce - longitudinal, 0.0, total);
    const double rear = total - front;
    const double roll_moment = telemetry_.mass * state_.contact_acceleration.y * car_.cg_height;
    const double front_share = front_roll_stiffness_ / (front_roll_stiffness_ + rear_roll_stiffness_);
    const double ft = std::clamp(roll_moment * front_share / car_.front.track_width, -front * 0.5, front * 0.5);
    const double rt = std::clamp(roll_moment * (1.0 - front_share) / car_.rear.track_width, -rear * 0.5, rear * 0.5);
    return {front * 0.5 - ft, front * 0.5 + ft, rear * 0.5 - rt, rear * 0.5 + rt};
}

std::array<double, 4> Vehicle::steering_angles() const {
    const double steer = std::tan(state_.steer_angle);
    const double lateral = 0.5 * car_.front.track_width * steer;
    return {std::atan2(car_.wheelbase * steer, car_.wheelbase - lateral),
            std::atan2(car_.wheelbase * steer, car_.wheelbase + lateral), 0.0, 0.0};
}

double Vehicle::gear_ratio(int gear) const {
    const auto& p = car_.powertrain;
    return p.final_drive * p.ratios[static_cast<std::size_t>(gear - 1)];
}

double Vehicle::input_shaft_speed(double ratio) const {
    return (state_.wheels[2].speed + state_.wheels[3].speed) * 0.5 * ratio;
}

bool Vehicle::shift_allowed(int gear) const {
    return gear > state_.gear || std::abs(input_shaft_speed(gear_ratio(gear))) < car_.powertrain.redline;
}

std::array<double, 2> Vehicle::drive_torques(double throttle, int requested_gear) {
    const auto& p = car_.powertrain;
    if (state_.shift_steps_remaining == 0 && requested_gear >= 1 && requested_gear <= static_cast<int>(p.ratios.size()) &&
        std::abs(requested_gear - state_.gear) == 1 && shift_allowed(requested_gear)) {
        state_.target_gear = requested_gear;
        state_.shift_steps_remaining = static_cast<int>(std::lround(p.shift_seconds / step_seconds));
    }
    const bool shifting = state_.shift_steps_remaining > 0;
    const bool fueled = state_.fuel_mass > 0.0;
    const double combustion = fueled && !shifting ? throttle : 0.0;
    const double omega = state_.engine_speed;
    const double density_ratio = air_density_ / 1.225;
    const double max_torque = std::min(engine_torque(p, omega), p.peak_power / std::max(omega, p.idle_speed));
    const double limiter = smoothstep((p.redline - omega) / 27.0);
    const double torque = max_torque * limiter * combustion * density_ratio;
    telemetry_.engine_power = torque * omega;
    if (fueled) {
        state_.fuel_mass = std::max(0.0, state_.fuel_mass - step_seconds * (0.00035 + telemetry_.engine_power * p.fuel_per_joule));
    }
    const double drag = (1.0 - combustion) * (26.0 + 0.025 * omega);
    const double free_engine = omega + (torque - drag) * step_seconds / p.engine_inertia;
    const double ratio = gear_ratio(state_.gear);
    const double shaft = input_shaft_speed(ratio);
    const double slip = free_engine - shaft;
    const bool backdriven = slip * shaft < 0.0;
    const double torque_scale = backdriven ? 1.0 / p.efficiency : p.efficiency;
    double clutch = 0.0;
    if (!shifting) {
        const double roll_on = smoothstep((shaft - 0.65 * p.idle_speed) / (p.launch_speed - 0.65 * p.idle_speed));
        const double launch = combustion * std::clamp((free_engine - p.idle_speed) / (p.launch_speed - p.idle_speed), 0.0, 1.0);
        const double shaft_response = step_seconds * ratio * ratio * torque_scale / (2.0 * car_.rear.wheel_inertia);
        const double compliance = 1.0 / 110.0 + step_seconds / p.engine_inertia + shaft_response;
        clutch = std::clamp(slip / compliance, -p.clutch_capacity * roll_on,
                            p.clutch_capacity * std::max(roll_on, launch));
    }
    state_.engine_speed = std::max(fueled ? p.idle_speed : 0.0, free_engine - clutch * step_seconds / p.engine_inertia);
    const double axle = clutch * ratio * torque_scale;
    const double lock_limit = p.differential_preload + std::abs(axle) * 0.5 * p.differential_ramp;
    const double lock = std::clamp((state_.wheels[3].speed - state_.wheels[2].speed) * p.differential_viscosity /
                                  (1.0 + 2.0 * p.differential_viscosity * step_seconds / car_.rear.wheel_inertia),
                                  -lock_limit, lock_limit);
    return {axle * 0.5 + lock, axle * 0.5 - lock};
}

void Vehicle::update_suspension() {
    const double moment_scale = telemetry_.mass * car_.cg_height;
    axis_step(moment_scale * state_.contact_acceleration.y, front_roll_stiffness_ + rear_roll_stiffness_, roll_damping_,
              car_.roll_inertia, state_.roll, state_.roll_rate);
    axis_step(-moment_scale * state_.contact_acceleration.x, pitch_stiffness_, pitch_damping_,
              car_.pitch_inertia, state_.pitch, state_.pitch_rate);
}

void Vehicle::step(Control control) {
    if (!std::isfinite(control.throttle) || !std::isfinite(control.brake) || !std::isfinite(control.steer)) {
        throw std::invalid_argument("non-finite vehicle control");
    }
    control.throttle = std::clamp(control.throttle, 0.0, 1.0);
    control.brake = std::clamp(control.brake, 0.0, 1.0);
    control.steer = std::clamp(control.steer, -1.0, 1.0);
    const double delta = control.steer * car_.steering_limit - state_.steer_angle;
    const double steering_step = car_.steering_rate * step_seconds;
    state_.steer_angle += std::clamp(delta, -steering_step, steering_step);
    const auto angles = steering_angles();
    const auto frame = road_frame(state_.pose.yaw, telemetry_.location.surface_normal);
    const double previous_s = telemetry_.location.s;
    const auto center = xy(state_.pose.position);
    const Vec2 air = Vec2{state_.vx, state_.vy} - frame.body(wind_);
    const double q = 0.5 * air_density_ * dot(air, air);
    telemetry_.aero_force = air * (-0.5 * air_density_ * car_.aero.drag_area * norm(air));
    telemetry_.front_downforce = q * car_.aero.front_downforce_area;
    telemetry_.rear_downforce = q * car_.aero.rear_downforce_area;
    telemetry_.mass = car_.base_mass + state_.fuel_mass;
    telemetry_.collided = false;
    const double g_normal = telemetry_.location.surface_normal.z * gravity;
    const Vec2 g_body{-frame.forward.z * gravity, -frame.left.z * gravity};
    const auto loads = normal_loads(frame.forward * state_.vx + frame.left * state_.vy);
    const auto drive = drive_torques(control.throttle, control.gear_request);
    const double speed = norm(Vec2{state_.vx, state_.vy});
    Vec2 contact_force = Vec2{state_.vx, state_.vy} * (-car_.rolling_resistance * telemetry_.mass * g_normal / std::max(0.6, speed));
    double moment = 0.0;
    double fastest_tread = 0.0;
    double available_static_grip = 0.0;
    for (std::size_t i = 0; i < state_.wheels.size(); ++i) {
        auto& wheel = state_.wheels[i];
        const bool front = i < 2;
        const auto& axle = front ? car_.front : car_.rear;
        const auto& tire = front ? front_tire_ : rear_tire_;
        const auto offset = wheel_offsets_[i];
        const Vec2 velocity = rotate(Vec2{state_.vx, state_.vy} + left_of(offset) * state_.yaw_rate, -angles[i]);
        const double tread = wheel.speed * axle.wheel_radius;
        const auto contact = track_.project(center + frame.world(offset), previous_s);
        const auto response = tire.step(velocity, tread, loads[i], contact.mu, wheel.relaxed_slip);
        const Vec2 force = rotate(response.force, angles[i]);
        contact_force = contact_force + force;
        moment += cross(offset, force);
        const double torque = front ? 0.0 : drive[i - 2];
        if (car_.brakes.abs_enabled && control.brake > 0.0 && std::abs(velocity.x) > 3.2) {
            const double slip = -std::copysign(1.0, velocity.x) * response.instantaneous_slip.x;
            if (slip > 0.135) {
                wheel.brake_scale = std::max(0.0, wheel.brake_scale - 34.0 * step_seconds);
            } else if (slip < 0.092) {
                wheel.brake_scale = std::min(1.0, wheel.brake_scale + 10.0 * step_seconds);
            }
        } else {
            wheel.brake_scale = 1.0;
        }
        const double brake = control.brake * car_.brakes.total_torque * 0.5 * wheel.brake_scale *
                             (front ? tuning_.front_brake_bias : 1.0 - tuning_.front_brake_bias);
        const double free_wheel = wheel.speed + step_seconds * (torque - axle.wheel_radius * response.force.x) / axle.wheel_inertia;
        wheel.speed = brake_wheel(free_wheel, step_seconds * brake / axle.wheel_inertia);
        fastest_tread = std::max(fastest_tread, std::abs(wheel.speed * axle.wheel_radius));
        if (control.brake > 0.0 && speed < 0.15) {
            available_static_grip += tire.grip_limit(loads[i], contact.mu);
        }
        telemetry_.wheels[i] = {contact, response.force, response.instantaneous_slip, loads[i], angles[i], torque, brake};
    }
    if (state_.shift_steps_remaining > 0 && --state_.shift_steps_remaining == 0) {
        if (shift_allowed(state_.target_gear)) {
            state_.gear = state_.target_gear;
        } else {
            state_.target_gear = state_.gear;
        }
    }

    const double inverse_mass = 1.0 / telemetry_.mass;
    state_.contact_acceleration = contact_force * inverse_mass;
    telemetry_.acceleration = state_.contact_acceleration + g_body + telemetry_.aero_force * inverse_mass;
    const auto accel = telemetry_.acceleration;
    const double next_vx = state_.vx + step_seconds * (accel.x + state_.yaw_rate * state_.vy);
    const double next_vy = state_.vy + step_seconds * (accel.y - state_.yaw_rate * state_.vx);
    state_.vx = next_vx;
    state_.vy = next_vy;
    state_.yaw_rate += step_seconds * moment / car_.yaw_inertia;

    const double hold = norm(g_body * telemetry_.mass + telemetry_.aero_force);
    const double hold_brakes = control.brake * car_.brakes.total_torque / std::max(car_.front.wheel_radius, car_.rear.wheel_radius);
    if (control.brake > 0.0 && control.throttle == 0.0 && norm(Vec2{state_.vx, state_.vy}) < 0.10 &&
        std::abs(state_.yaw_rate) < 0.08 && fastest_tread < 0.25 && hold <= std::min(hold_brakes, available_static_grip)) {
        state_.vx = state_.vy = state_.yaw_rate = 0.0;
        for (auto& wheel : state_.wheels) {
            wheel.speed = 0.0;
            wheel.relaxed_slip = {};
        }
        state_.contact_acceleration = g_body * -1.0 - telemetry_.aero_force * inverse_mass;
        telemetry_.acceleration = {};
    }

    update_suspension();
    state_.pose.yaw = std::remainder(state_.pose.yaw + state_.yaw_rate * step_seconds, 2.0 * pi);
    const Vec2 next = center + frame.world({state_.vx, state_.vy}) * step_seconds;
    state_.pose.position.x = next.x;
    state_.pose.position.y = next.y;
    resolve_barrier();
    update_pose(track_.project(xy(state_.pose.position), previous_s));
    ++state_.steps;
}

void Vehicle::resolve_barrier() {
    for (int pass = 0; pass < 4; ++pass) {
        const auto center = xy(state_.pose.position);
        const auto frame = road_frame(state_.pose.yaw, telemetry_.location.surface_normal);
        double penetration = 0.0;
        Vec2 outward{};
        Vec2 arm{};
        for (const auto offset : body_corners_) {
            const auto corner = track_.project(center + frame.world(offset), telemetry_.location.s);
            const auto left = corner.t - corner.left_width - corner.left_shoulder;
            const auto right = -corner.t - corner.right_width - corner.right_shoulder;
            const double depth = std::max(left, right);
            if (depth > penetration) {
                penetration = depth;
                outward = corner.left * (left > right ? 1.0 : -1.0);
                arm = offset;
            }
        }
        if (penetration == 0.0) {
            return;
        }
        telemetry_.collided = true;
        const Vec2 n = frame.body(outward);
        const double turn_arm = cross(arm, n);
        const double velocity = dot(Vec2{state_.vx, state_.vy}, n) + turn_arm * state_.yaw_rate;
        if (velocity > 0.0) {
            const double inv_mass = 1.0 / telemetry_.mass;
            const double impulse = 1.12 * velocity / (dot(n, n) * inv_mass + turn_arm * turn_arm / car_.yaw_inertia);
            state_.vx -= impulse * n.x * inv_mass;
            state_.vy -= impulse * n.y * inv_mass;
            state_.yaw_rate -= impulse * turn_arm / car_.yaw_inertia;
        }
        state_.pose.position.x -= outward.x * (penetration + 1e-4);
        state_.pose.position.y -= outward.y * (penetration + 1e-4);
    }
}

bool Vehicle::reset_if_slow() {
    if (norm(Vec2{state_.vx, state_.vy}) > 2.0 || std::abs(state_.yaw_rate) > 0.5) {
        return false;
    }
    place({telemetry_.location.s});
    return true;
}

}
