#pragma once

#include "math.hpp"

#include <stdexcept>

namespace gt3 {

constexpr double maximum_surface_mu = 4.0;

struct Weather {
    double air_temperature_k = 288.15;
    double air_pressure_pa = 101325.0;
    double relative_humidity = 0.50;
    double wind_speed_mps = 0.0;
    double wind_heading_rad = 0.0;
    double rain_rate_mps = 0.0;
    double road_temperature_k = 303.15;
    double road_wetness = 0.0;
    double road_mu_scale = 1.0;

    void validate() const {
        if (!(air_temperature_k >= 230.0 && air_temperature_k <= 335.0 &&
              air_pressure_pa >= 30000.0 && air_pressure_pa <= 120000.0 &&
              relative_humidity >= 0.0 && relative_humidity <= 1.0 &&
              wind_speed_mps >= 0.0 && wind_speed_mps <= 100.0 &&
              std::isfinite(wind_heading_rad) && std::isfinite(rain_rate_mps) && rain_rate_mps >= 0.0 &&
              road_temperature_k >= 230.0 && road_temperature_k <= 360.0 &&
              road_wetness >= 0.0 && road_wetness <= 1.0 &&
              road_mu_scale > 0.0 && road_mu_scale <= maximum_surface_mu && air_pressure_pa > vapor_pressure())) {
            throw std::invalid_argument("invalid scenario weather");
        }
    }

    double air_density() const {
        const double vapor = vapor_pressure();
        return ((air_pressure_pa - vapor) / 287.05 + vapor / 461.5) / air_temperature_k;
    }

    Vec2 wind_velocity() const {
        return {wind_speed_mps * std::cos(wind_heading_rad), wind_speed_mps * std::sin(wind_heading_rad)};
    }

    double effective_wetness() const {
        return 1.0 - (1.0 - road_wetness) * std::exp(-rain_rate_mps / 1.5e-5);
    }

private:
    double vapor_pressure() const {
        const double celsius = air_temperature_k - 273.15;
        return relative_humidity * 610.94 * std::exp(17.625 * celsius / (celsius + 243.04));
    }
};

}
