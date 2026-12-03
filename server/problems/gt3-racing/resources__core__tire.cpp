#include "tire.hpp"

#include <stdexcept>

namespace gt3 {
namespace {

double force_magnitude(double slip, double slope, double peak, double slide, double slide_slip) {
    if (slip < 1.0) {
        return slope * slip / (1.0 + slip * (slope / peak - 2.0 + slip));
    }
    if (slip >= slide_slip) {
        return slide;
    }
    const double curvature = peak * peak / slope;
    const double transition = 1.0 + (peak - slide) / (curvature * (slide_slip - 1.0));
    if (transition < slide_slip) {
        const double from_peak = slip - 1.0;
        const double from_slide = slide_slip - slip;
        if (slip <= transition) {
            return peak - curvature * from_peak * from_peak;
        }
        return slide + curvature * (transition - 1.0) / (slide_slip - transition) * from_slide * from_slide;
    }
    return mix(peak, slide, smoothstep((slip - 1.0) / (slide_slip - 1.0)));
}

}

Tire::Tire(const TireParameters& parameters, const Weather& weather, double pressure_ratio)
    : parameters_(parameters) {
    if (!(pressure_ratio >= 0.5 && pressure_ratio <= 1.5)) {
        throw std::invalid_argument("invalid tire pressure ratio");
    }
    const double temperature_error = weather.road_temperature_k - parameters.optimum_road_temperature;
    const double temperature_scale = std::max(0.62, 1.0 - parameters.temperature_sensitivity_per_k2 *
                                                           temperature_error * temperature_error);
    const double pressure_error = pressure_ratio - 1.0;
    grip_scale_ = temperature_scale * (1.0 - parameters.wet_grip_loss * weather.effective_wetness()) *
                  (1.0 - 1.6 * pressure_error * pressure_error);
    stiffness_scale_ = 1.0 + 0.60 * pressure_error;
}

double Tire::grip_limit(double normal_load, double road_mu) const {
    const auto& p = parameters_;
    const double load_grip = std::clamp(1.0 + p.load_sensitivity_per_n * (normal_load - p.reference_load), 0.45, 1.35);
    return p.mu_peak * normal_load * (road_mu * grip_scale_) * load_grip;
}

TireResponse Tire::step(Vec2 velocity, double tread_speed, double normal_load, double road_mu, Vec2& memory) const {
    if (!std::isfinite(road_mu) || road_mu <= 0.0) {
        throw std::invalid_argument("tire road_mu must be finite and positive");
    }
    if (!std::isfinite(normal_load)) {
        throw std::invalid_argument("tire normal load must be finite");
    }
    const double speed = std::max({3.0, std::abs(velocity.x), std::abs(tread_speed)});
    const Vec2 slip{(tread_speed - velocity.x) / speed, -velocity.y / speed};
    if (normal_load <= 0.0) {
        memory = {};
        return {{}, slip};
    }
    const auto& p = parameters_;
    const double blend = -std::expm1(-speed * step_seconds / p.relaxation_length);
    memory = memory + (slip - memory) * blend;
    const double friction = road_mu * grip_scale_;
    const double slip_scale = std::sqrt(friction);
    const double longitudinal_peak = p.peak_slip_ratio * slip_scale;
    const double lateral_peak = std::tan(p.peak_slip_angle) * slip_scale;
    const Vec2 combined{memory.x / longitudinal_peak, memory.y / lateral_peak};
    const double magnitude = norm(combined);
    if (magnitude == 0.0) {
        return {{}, slip};
    }
    const double load_scale = std::pow(normal_load / p.reference_load, 0.8);
    const Vec2 slope_components{p.longitudinal_stiffness * longitudinal_peak * combined.x,
                                p.cornering_stiffness * lateral_peak * combined.y};
    const double direction_length = norm(slope_components);
    const double slope = direction_length / magnitude * load_scale * stiffness_scale_;
    const double peak = grip_limit(normal_load, road_mu);
    const double force = force_magnitude(magnitude, slope, peak, peak * p.slide_ratio, p.slide_multiple);
    return {slope_components * (force / direction_length), slip};
}

}
