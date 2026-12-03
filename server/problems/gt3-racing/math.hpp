#pragma once

#if defined(__FAST_MATH__) || defined(_M_FP_FAST)
#error GT3 core requires strict floating-point semantics
#endif

#include <algorithm>
#include <cmath>

namespace gt3 {

constexpr double pi = 3.14159265358979323846;
constexpr double gravity = 9.80665;
constexpr double step_seconds = 0.001;

struct Vec2 {
    double x = 0.0;
    double y = 0.0;
};

struct Vec3 {
    double x = 0.0;
    double y = 0.0;
    double z = 0.0;
};

inline Vec2 operator+(Vec2 a, Vec2 b) { return {a.x + b.x, a.y + b.y}; }
inline Vec2 operator-(Vec2 a, Vec2 b) { return {a.x - b.x, a.y - b.y}; }
inline Vec2 operator*(Vec2 v, double k) { return {v.x * k, v.y * k}; }
inline Vec3 operator+(Vec3 a, Vec3 b) { return {a.x + b.x, a.y + b.y, a.z + b.z}; }
inline Vec3 operator-(Vec3 a, Vec3 b) { return {a.x - b.x, a.y - b.y, a.z - b.z}; }
inline Vec3 operator*(Vec3 v, double k) { return {v.x * k, v.y * k, v.z * k}; }
inline Vec2 xy(Vec3 v) { return {v.x, v.y}; }
inline Vec2 left_of(Vec2 v) { return {-v.y, v.x}; }
inline double dot(Vec2 a, Vec2 b) { return a.x * b.x + a.y * b.y; }
inline double dot(Vec3 a, Vec3 b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
inline double cross(Vec2 a, Vec2 b) { return a.x * b.y - a.y * b.x; }
inline Vec3 cross(Vec3 a, Vec3 b) {
    return {a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x};
}
inline double norm(Vec2 v) { return std::sqrt(dot(v, v)); }
inline double norm(Vec3 v) { return std::sqrt(dot(v, v)); }
inline Vec2 unit(Vec2 v) { return v * (1.0 / norm(v)); }
inline Vec3 unit(Vec3 v) { return v * (1.0 / norm(v)); }
inline double mix(double a, double b, double f) { return a + (b - a) * f; }
inline double smoothstep(double x) {
    const double u = std::clamp(x, 0.0, 1.0);
    return u * u * (3.0 - 2.0 * u);
}

}
