#pragma once

#include "car.hpp"
#include "weather.hpp"

namespace gt3 {

struct TireResponse {
    Vec2 force;
    Vec2 instantaneous_slip;
};

class Tire {
public:
    Tire(const TireParameters& parameters, const Weather& weather, double pressure_ratio);

    double grip_limit(double normal_load, double road_mu) const;
    TireResponse step(Vec2 velocity, double tread_speed, double normal_load, double road_mu, Vec2& relaxed_slip) const;

private:
    TireParameters parameters_;
    double grip_scale_;
    double stiffness_scale_;
};

}
