#pragma once

#include "vehicle.hpp"

#include <optional>
#include <vector>

namespace gt3 {

struct BaselinePoint {
    double s;
    double t;
    double speed_mps;
    double curvature;
};

enum class StartMode { standing, rolling };

class BaselineDriver {
public:
    BaselineDriver(const Track& track, const CarParameters& car, const TuningSchema& schema,
                   const Tuning& tuning, TireCompound compound);

    const std::vector<BaselinePoint>& line() const { return line_; }
    BaselinePoint target(double s) const;
    double estimated_lap_seconds() const { return estimated_lap_seconds_; }
    Spawn grid(StartMode mode, std::optional<double> start_speed_mps = std::nullopt) const;
    Control control(const VehicleState& state, const TrackLocation& location);
    void reset();

private:
    Vec3 path_position(double s) const;
    double gear_ratio(int gear) const;
    int gear_request(const VehicleState& state) const;

    const Track& track_;
    const CarParameters car_;
    const double spacing_;
    std::vector<BaselinePoint> line_;
    double estimated_lap_seconds_ = 0.0;
    double integral_ = 0.0;
    std::optional<double> previous_speed_;
    double speed_rate_ = 0.0;
    bool launch_pending_ = true;
};

}
