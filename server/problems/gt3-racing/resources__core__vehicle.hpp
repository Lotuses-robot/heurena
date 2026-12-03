#pragma once

#include "tire.hpp"
#include "track.hpp"

#include <cstdint>

namespace gt3 {

struct Control {
    double throttle = 0.0;
    double brake = 0.0;
    double steer = 0.0;
    int gear_request = 0;
};

struct Spawn {
    double s = 0.0;
    double t = 0.0;
    double yaw_offset = 0.0;
    double speed = 0.0;
    int gear = 1;
};

struct Pose {
    Vec3 position;
    double yaw;
    double roll;
    double pitch;
};

struct WheelState {
    double speed = 0.0;
    Vec2 relaxed_slip;
    double brake_scale = 1.0;
};

struct VehicleState {
    Pose pose{};
    double vx = 0.0;
    double vy = 0.0;
    double yaw_rate = 0.0;
    std::array<WheelState, 4> wheels;
    double roll = 0.0;
    double roll_rate = 0.0;
    double pitch = 0.0;
    double pitch_rate = 0.0;
    double steer_angle = 0.0;
    double engine_speed = 0.0;
    double fuel_mass = 0.0;
    Vec2 contact_acceleration;
    int gear = 1;
    int target_gear = 1;
    int shift_steps_remaining = 0;
    std::uint64_t steps = 0;
};

struct WheelTelemetry {
    TrackLocation contact;
    Vec2 force;
    Vec2 slip;
    double normal_load;
    double steer_angle;
    double drive_torque;
    double brake_torque;
};

struct Telemetry {
    TrackLocation location;
    std::array<WheelTelemetry, 4> wheels;
    Vec2 acceleration;
    double mass;
    double engine_power;
    Vec2 aero_force;
    double front_downforce;
    double rear_downforce;
    bool collided;
};

class Vehicle {
public:
    Vehicle(const Track& track, const CarParameters& car, const TuningSchema& schema, const Tuning& tuning,
            TireCompound compound, const Spawn& spawn = {});

    const VehicleState& state() const { return state_; }
    const Telemetry& telemetry() const { return telemetry_; }
    const Weather& weather() const { return track_.weather(); }
    TireCompound compound() const { return compound_; }
    void step(Control control);
    bool reset_if_slow();

private:
    void place(const Spawn& spawn);
    void update_pose(const TrackLocation& location);
    std::array<double, 4> normal_loads(Vec3 velocity) const;
    std::array<double, 4> steering_angles() const;
    double gear_ratio(int gear) const;
    double input_shaft_speed(double ratio) const;
    bool shift_allowed(int gear) const;
    std::array<double, 2> drive_torques(double throttle, int requested_gear);
    void update_suspension();
    void resolve_barrier();

    const Track& track_;
    CarParameters car_;
    Tuning tuning_;
    TireCompound compound_;
    Tire front_tire_;
    Tire rear_tire_;
    std::array<Vec2, 4> wheel_offsets_;
    std::array<Vec2, 4> body_corners_;
    double front_roll_stiffness_;
    double rear_roll_stiffness_;
    double pitch_stiffness_;
    double roll_damping_;
    double pitch_damping_;
    double air_density_;
    Vec2 wind_;
    VehicleState state_{};
    Telemetry telemetry_{};
};

}
