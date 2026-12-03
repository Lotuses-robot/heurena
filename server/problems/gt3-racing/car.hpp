#pragma once

#include "math.hpp"

#include <array>
#include <filesystem>
#include <string>
#include <vector>

namespace gt3 {

enum class TireCompound { dry, wet };

struct TireParameters {
    double mu_peak;
    double peak_slip_ratio;
    double peak_slip_angle;
    double slide_ratio;
    double slide_multiple;
    double longitudinal_stiffness;
    double cornering_stiffness;
    double relaxation_length;
    double reference_load;
    double load_sensitivity_per_n;
    double wet_grip_loss;
    double optimum_road_temperature;
    double temperature_sensitivity_per_k2;
};

struct AxleTires {
    TireParameters front;
    TireParameters rear;
};

struct AxleParameters {
    double track_width;
    double wheel_radius;
    double wheel_inertia;
    double spring_rate;
    double anti_roll_stiffness;
};

struct TorquePoint {
    double speed;
    double torque;
};

struct PowertrainParameters {
    std::vector<TorquePoint> torque_curve;
    std::array<double, 6> ratios;
    double peak_power;
    double redline;
    double idle_speed;
    double launch_speed;
    double engine_inertia;
    double final_drive;
    double efficiency;
    double shift_seconds;
    double clutch_capacity;
    double differential_preload;
    double differential_ramp;
    double differential_viscosity;
    double fuel_per_joule;
};

struct AeroParameters {
    double drag_area;
    double front_downforce_area;
    double rear_downforce_area;
};

struct BrakeParameters {
    double total_torque;
    bool abs_enabled;
};

struct CarParameters {
    std::string name;
    double base_mass;
    double wheelbase;
    double front_mass_fraction;
    double cg_height;
    double roll_inertia;
    double pitch_inertia;
    double yaw_inertia;
    double body_width;
    double front_overhang;
    double rear_overhang;
    double rolling_resistance;
    double steering_limit;
    double steering_rate;
    AxleParameters front;
    AxleParameters rear;
    AxleTires dry_tire;
    AxleTires wet_tire;
    PowertrainParameters powertrain;
    AeroParameters aero;
    BrakeParameters brakes;
};

struct Tuning {
    double rear_wing;
    double front_ride_height;
    double rear_ride_height;
    double spring_scale;
    double front_anti_roll_scale;
    double rear_anti_roll_scale;
    double differential_scale;
    double front_brake_bias;
    double tire_pressure;
    double fuel_mass;
};

struct TuningRange {
    const char* name;
    double Tuning::*member;
    double minimum;
    double maximum;
    double default_value;
};

class TuningSchema {
public:
    const std::array<TuningRange, 10>& ranges() const { return ranges_; }
    Tuning defaults() const;
    std::vector<std::string> validate(const Tuning& tuning) const;

private:
    friend TuningSchema load_tuning_schema(const std::filesystem::path& path);
    TuningSchema(std::array<TuningRange, 10> ranges, double maximum_rake);

    std::array<TuningRange, 10> ranges_;
    double maximum_rake_;
};

CarParameters load_car_parameters(const std::filesystem::path& path);
void validate_car_parameters(const CarParameters& car);
TuningSchema load_tuning_schema(const std::filesystem::path& path);
Tuning load_tuning(const std::filesystem::path& path, const TuningSchema& schema);

}
