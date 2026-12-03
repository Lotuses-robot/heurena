#include "track.hpp"

#include <limits>
#include <stdexcept>
#include <tuple>
#include <utility>

namespace gt3 {
namespace {

bool positive(double value) { return std::isfinite(value) && value > 0.0; }
bool nonnegative(double value) { return std::isfinite(value) && value >= 0.0; }

TrackPoint interpolate(const TrackPoint& a, const TrackPoint& b, double u) {
    return {a.position + (b.position - a.position) * u,
            mix(a.left_width, b.left_width, u), mix(a.right_width, b.right_width, u),
            mix(a.bank, b.bank, u), mix(a.left_shoulder, b.left_shoulder, u),
            mix(a.right_shoulder, b.right_shoulder, u)};
}

Vec3 hermite(Vec3 a, Vec3 b, Vec3 da, Vec3 db, double u) {
    const double v = 1.0 - u;
    return a + (b - a) * (u * u * (3.0 - 2.0 * u)) + da * (u * v * v) - db * (u * u * v);
}

double effective_pavement_mu(double mu, double weather_scale, double shoulder_scale) {
    constexpr double minimum_surface_mu = 1e-4;
    if (!(mu > 0.0 && mu <= maximum_surface_mu)) {
        throw std::invalid_argument("invalid track surface mu");
    }
    const double pavement = mu * weather_scale;
    const double shoulder = pavement * shoulder_scale;
    if (!(pavement >= minimum_surface_mu && pavement <= maximum_surface_mu &&
          shoulder >= minimum_surface_mu && shoulder <= maximum_surface_mu)) {
        throw std::invalid_argument("effective track surface mu outside supported range");
    }
    return pavement;
}

double section_fraction(double from_start, double to_end, double bend) {
    if (from_start == 0.0) {
        return 0.0;
    }
    if (to_end == 0.0) {
        return 1.0;
    }
    const double start_slope = from_start + to_end - bend;
    const double end_slope = from_start + to_end + bend;
    const double derivative = std::sqrt(bend >= 0.0 ? start_slope * start_slope + 4.0 * bend * from_start
                                                     : end_slope * end_slope - 4.0 * bend * to_end);
    return start_slope >= 0.0 ? 2.0 * from_start / (start_slope + derivative)
                              : (derivative - start_slope) / (2.0 * bend);
}

}

Track::Track(const TrackDefinition& definition, const Weather& weather)
    : weather_(weather), shoulder_mu_scale_(definition.shoulder_mu_scale) {
    weather_.validate();
    const auto& points = definition.centerline;
    const std::size_t count = points.size();
    if (count < 3) {
        throw std::invalid_argument("invalid track profile");
    }
    if (!(shoulder_mu_scale_ > 0.0 && shoulder_mu_scale_ <= maximum_surface_mu)) {
        throw std::invalid_argument("invalid track shoulder mu scale");
    }
    road_mu_ = effective_pavement_mu(definition.road_mu, weather_.road_mu_scale, shoulder_mu_scale_);

    constexpr double maximum_length = 100000.0;
    std::vector<double> chords(count);
    std::vector<Vec3> directions(count);
    double source_length = 0.0;
    for (std::size_t i = 0; i < count; ++i) {
        const auto& p = points[i];
        if (!std::isfinite(p.position.x) || !std::isfinite(p.position.y) || !std::isfinite(p.position.z) ||
            !positive(p.left_width) || !positive(p.right_width) || !nonnegative(p.left_shoulder) ||
            !nonnegative(p.right_shoulder) || !(std::abs(p.bank) < pi / 3.0)) {
            throw std::invalid_argument("invalid track centerline point");
        }
        const Vec3 chord = points[(i + 1) % count].position - p.position;
        chords[i] = norm(chord);
        if (!std::isfinite(chords[i]) || !(norm(xy(chord)) > 1e-5)) {
            throw std::invalid_argument("centerline has a repeated or vertical segment");
        }
        source_length += chords[i];
        if (source_length > maximum_length) {
            throw std::invalid_argument("centerline exceeds 100 km");
        }
    }
    for (std::size_t i = 0; i < count; ++i) {
        const std::size_t prev = (i + count - 1) % count;
        const Vec3 incoming = (points[i].position - points[prev].position) * (1.0 / chords[prev]);
        const Vec3 outgoing = (points[(i + 1) % count].position - points[i].position) * (1.0 / chords[i]);
        const Vec3 direction = incoming * chords[i] + outgoing * chords[prev];
        if (!(norm(xy(direction)) > 1e-9)) {
            throw std::invalid_argument("centerline has a cusp");
        }
        directions[i] = unit(direction);
    }

    samples_.push_back({0.0, points.front(), {}, 0.0, 0.0});
    for (std::size_t i = 0; i < count; ++i) {
        const auto j = (i + 1) % count;
        const auto a = points[i].position;
        const auto b = points[j].position;
        const auto da = directions[i] * chords[i];
        const auto db = directions[j] * chords[i];
        const auto divisions = static_cast<std::size_t>(std::ceil(chords[i] / 0.25));
        Vec3 prev = a;
        for (std::size_t k = 1; k <= divisions; ++k) {
            const double u = static_cast<double>(k) / static_cast<double>(divisions);
            const Vec3 pos = hermite(a, b, da, db, u);
            const double arc = norm(pos - prev);
            const double next_s = length_ + arc;
            while (static_cast<double>(samples_.size()) <= next_s) {
                const auto s = static_cast<double>(samples_.size());
                const double f = (s - length_) / arc;
                auto point = interpolate(points[i], points[j], (static_cast<double>(k - 1) + f) /
                                                              static_cast<double>(divisions));
                point.position = prev + (pos - prev) * f;
                samples_.push_back({s, point, {}, 0.0, 0.0});
            }
            prev = pos;
            length_ = next_s;
        }
    }
    if (length_ - samples_.back().s < 1e-6) {
        samples_.pop_back();
    }
    const auto size = samples_.size();
    if (size < 3) {
        throw std::invalid_argument("centerline is too short");
    }
    for (std::size_t i = 0; i < size; ++i) {
        const Vec3 p = samples_[i].point.position;
        const Vec3 a = p - samples_[(i + size - 1) % size].point.position;
        const Vec3 b = samples_[(i + 1) % size].point.position - p;
        const auto before = norm(xy(a));
        const auto after = norm(xy(b));
        const auto span = norm(xy(a + b));
        if (!(before > 1e-8 && after > 1e-8 && span > 1e-8)) {
            throw std::invalid_argument("resampled track has a degenerate segment");
        }
        const Vec3 direction = unit(a) + unit(b);
        if (!(norm(xy(direction)) > 1e-8)) {
            throw std::invalid_argument("resampled track has a cusp");
        }
        samples_[i].tangent = unit(direction);
        samples_[i].curvature = 2.0 * cross(xy(a), xy(b)) / (before * after * span);
        const Vec2 grade_before{before, a.z};
        const Vec2 grade_after{after, b.z};
        samples_[i].vertical_curvature = 2.0 * cross(grade_before, grade_after) /
                                         (norm(grade_before) * norm(grade_after) * norm(grade_before + grade_after));
    }

    for (const auto& zone : definition.surfaces) {
        if (!nonnegative(zone.from_s) || !nonnegative(zone.to_s) || zone.from_s >= length_ ||
            zone.to_s >= length_ || zone.from_s == zone.to_s) {
            throw std::invalid_argument("invalid surface interval");
        }
        const double mu = effective_pavement_mu(zone.mu, weather_.road_mu_scale, shoulder_mu_scale_);
        if (zone.from_s < zone.to_s) {
            surfaces_.push_back({zone.from_s, zone.to_s, mu});
        } else {
            surfaces_.push_back({zone.from_s, length_, mu});
            if (zone.to_s > 0.0) {
                surfaces_.push_back({0.0, zone.to_s, mu});
            }
        }
    }
    std::sort(surfaces_.begin(), surfaces_.end(), [](auto a, auto b) { return a.from_s < b.from_s; });
    for (std::size_t i = 1; i < surfaces_.size(); ++i) {
        if (surfaces_[i].from_s < surfaces_[i - 1].to_s) {
            throw std::invalid_argument("surface intervals overlap");
        }
    }

    gates_.push_back(definition.start_finish_s);
    gates_.insert(gates_.end(), definition.checkpoints_s.begin(), definition.checkpoints_s.end());
    double last_gate = 0.0;
    for (std::size_t i = 0; i < gates_.size(); ++i) {
        if (!nonnegative(gates_[i]) || gates_[i] >= length_) {
            throw std::invalid_argument("gate is outside the centerline arc");
        }
        const double offset = wrap(gates_[i] - gates_.front());
        if (i != 0 && offset <= last_gate) {
            throw std::invalid_argument("checkpoints must be ordered forward from the start line");
        }
        last_gate = offset;
        const auto location = sample(gates_[i]);
        gate_lines_.push_back({xy(location.position), unit(xy(location.tangent)), location.left_width, location.right_width});
    }
    build_index(0, size);
}

double Track::wrap(double s) const {
    if (s >= 0.0 && s < length_) {
        return s;
    }
    const double r = std::fmod(s, length_);
    return r < 0.0 && r + length_ < length_ ? r + length_ : std::max(0.0, r);
}

double Track::segment_end(std::size_t segment) const {
    return segment + 1 < samples_.size() ? samples_[segment + 1].s : length_;
}

TrackLocation Track::locate(std::size_t segment, double fraction, double t) const {
    const auto& a = samples_[segment];
    const auto& b = samples_[(segment + 1) % samples_.size()];
    const double s = wrap(mix(a.s, segment_end(segment), fraction));
    const auto p = interpolate(a.point, b.point, fraction);
    const Vec3 direction = a.tangent + (b.tangent - a.tangent) * fraction;
    const Vec3 tangent = unit(direction);
    const Vec2 left = unit(left_of(xy(direction)));
    const Vec3 lateral{left.x, left.y, std::tan(p.bank)};
    const Vec3 normal = unit(cross(tangent, lateral));
    const Surface surface = t > p.left_width + p.left_shoulder || -t > p.right_width + p.right_shoulder
        ? Surface::beyond_barrier : t > p.left_width || -t > p.right_width ? Surface::shoulder : Surface::road;
    double mu = road_mu_;
    const auto zone = std::upper_bound(surfaces_.begin(), surfaces_.end(), s,
                                      [](double value, const SurfaceZone& z) { return value < z.from_s; });
    if (zone != surfaces_.begin() && s < (zone - 1)->to_s) {
        mu = (zone - 1)->mu;
    }
    if (surface != Surface::road) {
        mu *= shoulder_mu_scale_;
    }
    return {s, t, p.position + lateral * t, tangent, left, normal,
            mix(a.curvature, b.curvature, fraction), p.bank, p.left_width, p.right_width,
            p.left_shoulder, p.right_shoulder, mu, surface, mix(a.vertical_curvature, b.vertical_curvature, fraction)};
}

TrackLocation Track::sample(double s, double t) const {
    if (!std::isfinite(s) || !std::isfinite(t)) {
        throw std::invalid_argument("non-finite track coordinate");
    }
    s = wrap(s);
    const auto segment = std::min(static_cast<std::size_t>(s), samples_.size() - 1);
    const double begin = samples_[segment].s;
    return locate(segment, (s - begin) / (segment_end(segment) - begin), t);
}

std::size_t Track::build_index(std::size_t begin, std::size_t end) {
    const auto id = index_.size();
    const auto first = xy(samples_[begin].point.position);
    index_.push_back({first, first, begin, end, 0, 0, 0.0});
    if (end - begin > 8) {
        const auto mid = begin + (end - begin) / 2;
        const auto left = build_index(begin, mid);
        const auto right = build_index(mid, end);
        index_[id].left = left;
        index_[id].right = right;
        index_[id].min = {std::min(index_[left].min.x, index_[right].min.x),
                          std::min(index_[left].min.y, index_[right].min.y)};
        index_[id].max = {std::max(index_[left].max.x, index_[right].max.x),
                          std::max(index_[left].max.y, index_[right].max.y)};
        index_[id].reach_sq = std::max(index_[left].reach_sq, index_[right].reach_sq);
    } else {
        auto& node = index_[id];
        double reach = 0.0;
        for (auto i = begin; i <= end; ++i) {
            const auto& point = samples_[i % samples_.size()].point;
            const auto p = xy(point.position);
            node.min = {std::min(node.min.x, p.x), std::min(node.min.y, p.y)};
            node.max = {std::max(node.max.x, p.x), std::max(node.max.y, p.y)};
            reach = std::max({reach, point.left_width + point.left_shoulder, point.right_width + point.right_shoulder});
        }
        node.reach_sq = reach * reach;
    }
    return id;
}

double Track::box_distance(const Node& node, Vec2 p) const {
    const auto delta = p - Vec2{std::clamp(p.x, node.min.x, node.max.x), std::clamp(p.y, node.min.y, node.max.y)};
    return dot(delta, delta);
}

void Track::search_index(std::size_t id, Vec2 p, Projection& best) const {
    const auto& node = index_[id];
    const double limit = best.in_corridor ? best.distance_sq : std::max(best.distance_sq, node.reach_sq);
    if (box_distance(node, p) > limit) {
        return;
    }
    if (node.left != 0) {
        const bool left_first = box_distance(index_[node.left], p) <= box_distance(index_[node.right], p);
        search_index(left_first ? node.left : node.right, p, best);
        search_index(left_first ? node.right : node.left, p, best);
        return;
    }
    for (auto i = node.begin; i < node.end; ++i) {
        consider_projection(i, p, std::nullopt, best);
    }
}

void Track::consider_projection(std::size_t i, Vec2 p, std::optional<double> previous_s, Projection& best) const {
    const auto& a = samples_[i];
    const auto& b = samples_[(i + 1) % samples_.size()];
    const Vec2 from_a = p - xy(a.point.position);
    const Vec2 chord = xy(b.point.position) - xy(a.point.position);
    const double from_start = dot(from_a, xy(a.tangent));
    const double to_end = dot(xy(b.point.position) - p, xy(b.tangent));

    double fraction = 0.0;
    bool in_corridor = false;
    if (from_start >= 0.0 && to_end >= 0.0) {
        fraction = section_fraction(from_start, to_end, dot(chord, xy(b.tangent - a.tangent)));
        const Vec2 left = unit(left_of(xy(a.tangent + (b.tangent - a.tangent) * fraction)));
        const double t = dot(from_a - chord * fraction, left);
        in_corridor = t <= mix(a.point.left_width, b.point.left_width, fraction) +
                           mix(a.point.left_shoulder, b.point.left_shoulder, fraction) &&
                     -t <= mix(a.point.right_width, b.point.right_width, fraction) +
                           mix(a.point.right_shoulder, b.point.right_shoulder, fraction);
    }
    if (!in_corridor) {
        if (best.in_corridor) {
            return;
        }
        fraction = std::clamp(dot(from_a, chord) / dot(chord, chord), 0.0, 1.0);
    }
    const auto residual = from_a - chord * fraction;
    const double distance_sq = dot(residual, residual);
    const double progress_delta = in_corridor && previous_s
        ? std::abs(std::remainder(mix(a.s, segment_end(i), fraction) - *previous_s, length_)) : 0.0;
    if (in_corridor != best.in_corridor || std::tie(progress_delta, distance_sq, i) <
                                           std::tie(best.progress_delta, best.distance_sq, best.segment)) {
        best = {i, fraction, distance_sq, progress_delta, in_corridor};
    }
}

TrackLocation Track::project(Vec2 p) const {
    return project_from(p, std::nullopt);
}

TrackLocation Track::project(Vec2 p, double previous_s) const {
    if (!std::isfinite(previous_s)) {
        throw std::invalid_argument("non-finite projection hint");
    }
    return project_from(p, wrap(previous_s));
}

TrackLocation Track::project_from(Vec2 p, std::optional<double> previous_s) const {
    if (!std::isfinite(p.x) || !std::isfinite(p.y)) {
        throw std::invalid_argument("non-finite world coordinate");
    }
    Projection best{0, 0.0, std::numeric_limits<double>::infinity(), 0.0, false};
    if (previous_s) {
        const auto size = samples_.size();
        const auto center = std::min(static_cast<std::size_t>(*previous_s), size - 1);
        const auto radius = std::min<std::size_t>(8, size / 2);
        const auto count = std::min(size, 2 * radius + 1);
        auto segment = (center + size - radius) % size;
        for (std::size_t n = 0; n < count; ++n) {
            consider_projection(segment, p, previous_s, best);
            segment = (segment + 1) % size;
        }
    } else {
        search_index(0, p, best);
    }
    const auto center = locate(best.segment, best.fraction, 0.0);
    const double t = dot(p - xy(center.position), center.left);
    auto result = locate(best.segment, best.fraction, t);
    result.position.x = p.x;
    result.position.y = p.y;
    return result;
}

std::vector<GateCrossing> Track::crossings(const TrackLocation& from, const TrackLocation& to) const {
    constexpr double tolerance = 1e-9;
    const Vec2 from_position = xy(from.position);
    const Vec2 to_position = xy(to.position);
    const Vec2 travel = to_position - from_position;
    std::vector<std::pair<double, std::size_t>> found;
    for (std::size_t i = 0; i < gate_lines_.size(); ++i) {
        const auto& gate = gate_lines_[i];
        const Vec2 start = from_position - gate.center;
        const double from_side = dot(start, gate.forward);
        const double to_side = dot(to_position - gate.center, gate.forward);
        if ((from_side < -tolerance && to_side >= -tolerance) || (from_side > tolerance && to_side <= tolerance)) {
            const double fraction = std::min(1.0, from_side / (from_side - to_side));
            const double offset = dot(start + travel * fraction, left_of(gate.forward));
            if (offset >= -gate.right_width - tolerance && offset <= gate.left_width + tolerance) {
                found.emplace_back(fraction, i);
            }
        }
    }
    std::sort(found.begin(), found.end());
    std::vector<GateCrossing> result;
    for (const auto& hit : found) {
        result.push_back({hit.second, dot(travel, gate_lines_[hit.second].forward) > 0.0});
    }
    return result;
}

TrackDefinition make_synthetic_track() {
    TrackDefinition track;
    for (int i = 0; i < 48; ++i) {
        const double a = 2.0 * pi * i / 48.0;
        track.centerline.push_back({{68.0 * std::cos(a), 42.0 * std::sin(a), 2.5 * std::sin(2.0 * a)},
                                    5.5 + 0.5 * std::cos(a), 5.5, -0.045 + 0.065 * std::sin(a), 1.4, 1.8});
    }
    track.surfaces = {{35.0, 90.0, 0.82}, {145.0, 200.0, 1.10}};
    track.checkpoints_s = {90.0, 175.0, 260.0};
    return track;
}

}
