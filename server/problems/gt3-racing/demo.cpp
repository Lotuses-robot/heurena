#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <iostream>
#include <locale>
#include <sstream>
#include <string>
#include <string_view>
#include <vector>

namespace {

constexpr std::size_t observation_fields = 72;
constexpr double steering_limit = 0.39;
constexpr double wheelbase = 2.507;
constexpr double redline_rad_s = 968.6577;

std::vector<long long> fields(const std::string& line, std::string_view head, std::size_t count) {
    std::istringstream stream(line);
    stream.imbue(std::locale::classic());
    std::string token;
    if (!(stream >> token) || token != head) {
        throw std::runtime_error("unexpected line");
    }
    std::vector<long long> values;
    values.reserve(count);
    long long value = 0;
    while (stream >> value) {
        values.push_back(value);
    }
    if (!stream.eof() || values.size() != count) {
        throw std::runtime_error("malformed line");
    }
    return values;
}

struct Handshake {
    std::array<long long, 10> defaults{};
    bool wet = false;
    bool ready = false;
};

Handshake read_handshake() {
    Handshake handshake;
    std::size_t tuning_seen = 0;
    std::string line;
    while (std::getline(std::cin, line)) {
        std::istringstream stream(line);
        stream.imbue(std::locale::classic());
        std::string head;
        if (!(stream >> head)) {
            continue;
        }
        if (head == "WEATHER") {
            std::array<long long, 9> weather{};
            for (auto& value : weather) {
                if (!(stream >> value)) {
                    throw std::runtime_error("malformed weather");
                }
            }
            handshake.wet = weather[5] > 0 || weather[7] > 0;
        } else if (head == "TUNE") {
            long long index = 0;
            long long minimum = 0;
            long long maximum = 0;
            long long default_value = 0;
            long long scale = 0;
            std::string name;
            if (!(stream >> index >> name >> minimum >> maximum >> default_value >> scale) || index < 0 ||
                index > 9) {
                throw std::runtime_error("malformed tuning range");
            }
            handshake.defaults[static_cast<std::size_t>(index)] = default_value;
            ++tuning_seen;
        } else if (head == "GO") {
            if (tuning_seen != handshake.defaults.size()) {
                throw std::runtime_error("missing tuning ranges");
            }
            handshake.ready = true;
            return handshake;
        }
    }
    throw std::runtime_error("handshake ended early");
}

void send_line(const std::string& line) {
    std::cout << line << '\n';
    std::cout.flush();
}

struct Control {
    int throttle = 0;
    int brake = 0;
    int steer = 0;
    int gear = 0;
};

Control drive(const std::vector<long long>& observation, bool wet, bool& launching) {
    const double speed = std::max(0LL, observation[7]) / 1000.0;
    const double engine = static_cast<double>(observation[13]) / 1000.0;
    const double lateral_error = static_cast<double>(observation[16]) / 1000.0;
    const double heading_error = static_cast<double>(observation[17]) / 1000.0;
    const int gear = static_cast<int>(observation[11]);
    const int target_gear = static_cast<int>(observation[12]);
    const double lateral_grip = wet ? 4.5 : 7.0;
    const double braking_grip = wet ? 4.0 : 6.5;
    double limit = wet ? 45.0 : 55.0;
    std::array<double, 31> curvatures{};
    std::array<double, 31> distances{};
    curvatures[0] = static_cast<double>(observation[18]);
    distances[0] = 0.0;
    for (std::size_t i = 0; i < 30; ++i) {
        curvatures[i + 1] = static_cast<double>(observation[19 + i]);
        distances[i + 1] = static_cast<double>(i + 1) * 10.0;
    }
    for (std::size_t i = 0; i < curvatures.size(); ++i) {
        const double curvature = std::abs(curvatures[i]) / 1000000.0;
        const double corner_speed = std::sqrt(lateral_grip / std::max(curvature, 1e-7));
        limit = std::min(limit, std::sqrt(corner_speed * corner_speed + 2.0 * braking_grip * distances[i]));
    }
    Control control;
    if (launching) {
        control.throttle = 900;
        control.brake = 800;
        if (engine >= 300.0 || speed > 0.5) {
            launching = false;
        }
    }
    if (!launching) {
        const double error = limit - speed;
        if (observation[69] != 0 || observation[70] != 0) {
            control.throttle = 0;
            control.brake = 1000;
        } else if (error > 0.5) {
            control.throttle = static_cast<int>(std::llround(std::clamp(0.3 + error * 0.12, 0.0, 1.0) * 1000.0));
        } else if (error < -1.0) {
            control.brake = static_cast<int>(std::llround(std::clamp(-error * 0.18, 0.15, 1.0) * 1000.0));
        } else {
            control.throttle = static_cast<int>(std::llround(std::clamp(0.25 + error * 0.15, 0.0, 0.5) * 1000.0));
        }
        const double rear_slip_x =
            std::max(std::abs(static_cast<double>(observation[60])), std::abs(static_cast<double>(observation[61]))) /
            10000.0;
        if (rear_slip_x > 0.10) {
            const double traction = std::clamp(1.0 - (rear_slip_x - 0.10) * 5.0, 0.0, 1.0);
            control.throttle = static_cast<int>(std::llround(control.throttle * traction));
        }
    }
    const double feedforward = std::atan(wheelbase * static_cast<double>(observation[18]) / 1000000.0);
    const double steer_angle = feedforward - (0.035 * lateral_error + 0.8 * heading_error);
    control.steer = static_cast<int>(std::llround(std::clamp(steer_angle / steering_limit, -1.0, 1.0) * 1000.0));
    if (gear == target_gear) {
        if (gear < 6 && speed > 5.0 && engine > 0.93 * redline_rad_s) {
            control.gear = gear + 1;
        } else if (gear > 1 && speed > 3.0 && engine < 0.50 * redline_rad_s) {
            control.gear = gear - 1;
        }
    }
    return control;
}

}

int main() {
    try {
        const Handshake handshake = read_handshake();
        if (!handshake.ready) {
            return 1;
        }
        send_line("CAR 0");
        send_line(handshake.wet ? "TIRE wet" : "TIRE dry");
        std::ostringstream setup;
        setup.imbue(std::locale::classic());
        setup << "SETUP";
        for (const auto value : handshake.defaults) {
            setup << ' ' << value;
        }
        send_line(setup.str());
        send_line("READY");
        bool launching = true;
        std::string line;
        while (std::getline(std::cin, line)) {
            if (line.rfind("OBS ", 0) == 0) {
                const auto observation = fields(line, "OBS", observation_fields);
                if (observation[3] != 0) {
                    continue;
                }
                const auto control = drive(observation, handshake.wet, launching);
                std::ostringstream command;
                command.imbue(std::locale::classic());
                command << "CTL " << control.throttle << ' ' << control.brake << ' ' << control.steer << ' '
                        << control.gear;
                send_line(command.str());
            } else if (line.rfind("END", 0) == 0) {
                return 0;
            }
        }
        return 0;
    } catch (const std::exception& error) {
        std::cerr << "demo: " << error.what() << '\n';
        return 1;
    }
}
