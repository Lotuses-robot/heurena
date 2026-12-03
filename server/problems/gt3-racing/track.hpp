#pragma once

#include "weather.hpp"

#include <cstddef>
#include <filesystem>
#include <optional>
#include <vector>

namespace gt3 {

struct TrackPoint {
    Vec3 position;
    double left_width;
    double right_width;
    double bank;
    double left_shoulder;
    double right_shoulder;
};

struct SurfaceZone {
    double from_s;
    double to_s;
    double mu;
};

struct TrackDefinition {
    std::vector<TrackPoint> centerline;
    double road_mu = 1.0;
    double shoulder_mu_scale = 0.72;
    std::vector<SurfaceZone> surfaces;
    double start_finish_s = 0.0;
    std::vector<double> checkpoints_s;
};

enum class Surface { road, shoulder, beyond_barrier };

struct TrackLocation {
    double s;
    double t;
    Vec3 position;
    Vec3 tangent;
    Vec2 left;
    Vec3 surface_normal;
    double curvature;
    double bank;
    double left_width;
    double right_width;
    double left_shoulder;
    double right_shoulder;
    double mu;
    Surface surface;
    double vertical_curvature = 0.0;
};

struct GateCrossing {
    std::size_t index;
    bool forward;
};

class Track {
public:
    Track(const TrackDefinition& definition, const Weather& weather);

    const Weather& weather() const { return weather_; }
    double length() const { return length_; }
    std::size_t sample_count() const { return samples_.size(); }
    const std::vector<double>& gates() const { return gates_; }
    double wrap(double s) const;
    TrackLocation sample(double s, double t = 0.0) const;
    TrackLocation project(Vec2 position) const;
    TrackLocation project(Vec2 position, double previous_s) const;
    std::vector<GateCrossing> crossings(const TrackLocation& from, const TrackLocation& to) const;

private:
    struct Station {
        double s;
        TrackPoint point;
        Vec3 tangent;
        double curvature;
        double vertical_curvature;
    };

    struct Node {
        Vec2 min;
        Vec2 max;
        std::size_t begin;
        std::size_t end;
        std::size_t left;
        std::size_t right;
        double reach_sq;
    };

    struct Projection {
        std::size_t segment;
        double fraction;
        double distance_sq;
        double progress_delta;
        bool in_corridor;
    };

    struct GateLine {
        Vec2 center;
        Vec2 forward;
        double left_width;
        double right_width;
    };

    std::size_t build_index(std::size_t begin, std::size_t end);
    void search_index(std::size_t node, Vec2 position, Projection& best) const;
    void consider_projection(std::size_t segment, Vec2 position, std::optional<double> previous_s, Projection& best) const;
    double box_distance(const Node& node, Vec2 position) const;
    double segment_end(std::size_t segment) const;
    TrackLocation locate(std::size_t segment, double fraction, double t) const;
    TrackLocation project_from(Vec2 position, std::optional<double> previous_s) const;

    std::vector<Station> samples_;
    std::vector<Node> index_;
    std::vector<SurfaceZone> surfaces_;
    std::vector<double> gates_;
    std::vector<GateLine> gate_lines_;
    double length_ = 0.0;
    const Weather weather_;
    double road_mu_;
    double shoulder_mu_scale_;
};

TrackDefinition load_track_definition(const std::filesystem::path& path);
TrackDefinition make_synthetic_track();

}
