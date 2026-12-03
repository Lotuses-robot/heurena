#include "car.hpp"
#include "track.hpp"

#include <fstream>
#include <initializer_list>
#include <iterator>
#include <locale>
#include <map>
#include <sstream>
#include <stdexcept>
#include <string_view>
#include <utility>
#include <variant>

namespace gt3 {
namespace {

struct Json {
    using Array = std::vector<Json>;
    using Object = std::map<std::string, Json>;
    std::variant<std::nullptr_t, bool, double, std::string, Array, Object> value;

    template<class T> const T& as() const {
        if (const auto* result = std::get_if<T>(&value)) {
            return *result;
        }
        throw std::invalid_argument("unexpected JSON type");
    }

    const Json* find(const std::string& name) const {
        const auto& object = as<Object>();
        const auto it = object.find(name);
        return it == object.end() ? nullptr : &it->second;
    }

    const Json& at(const std::string& name) const {
        if (const auto* entry = find(name)) {
            return *entry;
        }
        throw std::invalid_argument("missing JSON field: " + name);
    }

    double number(const std::string& name) const { return at(name).as<double>(); }
};

class JsonReader {
public:
    explicit JsonReader(std::string_view text) : text_(text) {}

    Json read() {
        auto result = value(0);
        whitespace();
        if (pos_ != text_.size()) {
            fail();
        }
        return result;
    }

private:
    [[noreturn]] void fail() const {
        throw std::invalid_argument("invalid JSON at byte " + std::to_string(pos_));
    }

    char peek() const { return pos_ < text_.size() ? text_[pos_] : '\0'; }
    bool take(char c) {
        if (pos_ < text_.size() && text_[pos_] == c) {
            ++pos_;
            return true;
        }
        return false;
    }

    void require(char c) { if (!take(c)) { fail(); } }
    void whitespace() {
        while (peek() == ' ' || peek() == '\t' || peek() == '\n' || peek() == '\r') {
            ++pos_;
        }
    }

    Json value(unsigned depth) {
        if (depth > 64) {
            fail();
        }
        whitespace();
        switch (peek()) {
        case '{': {
            ++pos_;
            whitespace();
            Json::Object object;
            if (!take('}')) {
                do {
                    whitespace();
                    auto key = string();
                    whitespace();
                    require(':');
                    if (!object.emplace(std::move(key), value(depth + 1)).second) {
                        fail();
                    }
                    whitespace();
                } while (take(','));
                require('}');
            }
            return {std::move(object)};
        }
        case '[': {
            ++pos_;
            whitespace();
            Json::Array array;
            if (!take(']')) {
                do {
                    array.push_back(value(depth + 1));
                    whitespace();
                } while (take(','));
                require(']');
            }
            return {std::move(array)};
        }
        case '"': return {string()};
        case 't': return literal("true", Json{true});
        case 'f': return literal("false", Json{false});
        case 'n': return literal("null", Json{nullptr});
        default: return {number()};
        }
    }

    Json literal(std::string_view token, Json result) {
        if (text_.substr(pos_, token.size()) != token) {
            fail();
        }
        pos_ += token.size();
        return result;
    }

    static bool digit(char c) { return c >= '0' && c <= '9'; }
    void digits() {
        if (!digit(peek())) {
            fail();
        }
        while (digit(peek())) {
            ++pos_;
        }
    }

    double number() {
        const auto begin = pos_;
        take('-');
        if (!take('0')) {
            digits();
        }
        if (take('.')) {
            digits();
        }
        if (take('e') || take('E')) {
            if (!take('+')) {
                take('-');
            }
            digits();
        }
        std::istringstream stream(std::string{text_.substr(begin, pos_ - begin)});
        stream.imbue(std::locale::classic());
        double result;
        if (!(stream >> result) || !std::isfinite(result)) {
            fail();
        }
        return result;
    }

    unsigned hex4() {
        unsigned result = 0;
        for (int i = 0; i < 4; ++i) {
            const char c = peek();
            unsigned n;
            if (digit(c)) {
                n = static_cast<unsigned>(c - '0');
            } else if (c >= 'a' && c <= 'f') {
                n = static_cast<unsigned>(c - 'a' + 10);
            } else if (c >= 'A' && c <= 'F') {
                n = static_cast<unsigned>(c - 'A' + 10);
            } else {
                fail();
            }
            result = result * 16 + n;
            ++pos_;
        }
        return result;
    }

    void unicode(std::string& out) {
        unsigned code = hex4();
        if (code >= 0xd800 && code <= 0xdbff) {
            require('\\');
            require('u');
            const unsigned low = hex4();
            if (low < 0xdc00 || low > 0xdfff) {
                fail();
            }
            code = 0x10000 + ((code - 0xd800) << 10) + (low - 0xdc00);
        } else if (code >= 0xdc00 && code <= 0xdfff) {
            fail();
        }
        if (code < 0x80) {
            out.push_back(static_cast<char>(code));
            return;
        }
        const int extra = code < 0x800 ? 1 : code < 0x10000 ? 2 : 3;
        const unsigned lead = extra == 1 ? 0xc0 : extra == 2 ? 0xe0 : 0xf0;
        out.push_back(static_cast<char>(lead | (code >> (6 * extra))));
        for (int i = extra - 1; i >= 0; --i) {
            out.push_back(static_cast<char>(0x80 | ((code >> (6 * i)) & 0x3f)));
        }
    }

    std::string string() {
        require('"');
        std::string out;
        while (!take('"')) {
            const char c = peek();
            if (static_cast<unsigned char>(c) < 0x20) {
                fail();
            }
            ++pos_;
            if (c != '\\') {
                out.push_back(c);
                continue;
            }
            switch (peek()) {
            case '"': out.push_back('"'); break;
            case '\\': out.push_back('\\'); break;
            case '/': out.push_back('/'); break;
            case 'b': out.push_back('\b'); break;
            case 'f': out.push_back('\f'); break;
            case 'n': out.push_back('\n'); break;
            case 'r': out.push_back('\r'); break;
            case 't': out.push_back('\t'); break;
            case 'u': ++pos_; unicode(out); continue;
            default: fail();
            }
            ++pos_;
        }
        return out;
    }

    std::string_view text_;
    std::size_t pos_ = 0;
};

Json read_json(const std::filesystem::path& path) {
    std::ifstream stream(path, std::ios::binary);
    if (!stream) {
        throw std::runtime_error("cannot open " + path.string());
    }
    const std::string text{std::istreambuf_iterator<char>(stream), std::istreambuf_iterator<char>()};
    try {
        return JsonReader(text).read();
    } catch (const std::invalid_argument& error) {
        throw std::invalid_argument(path.string() + ": " + error.what());
    }
}

const Json& parameter(const Json& section, const char* name) {
    const auto& entry = section.at(name);
    const auto& source = entry.at("provenance").as<std::string>();
    if (source != "publicly_verified" && source != "estimate" && source != "to_calibrate") {
        throw std::invalid_argument(std::string("invalid provenance: ") + name);
    }
    return entry.at("value");
}

double field(const Json& section, const char* name) { return parameter(section, name).as<double>(); }

AxleParameters axle(const Json& section) {
    return {field(section, "track_width_m"), field(section, "wheel_radius_m"), field(section, "wheel_inertia_kg_m2"),
            field(section, "spring_rate_n_m"), field(section, "anti_roll_stiffness_nm_rad")};
}

constexpr std::pair<const char*, double TireParameters::*> tire_fields[] = {
    {"mu_peak", &TireParameters::mu_peak},
    {"peak_slip_ratio", &TireParameters::peak_slip_ratio},
    {"peak_slip_angle_rad", &TireParameters::peak_slip_angle},
    {"slide_ratio", &TireParameters::slide_ratio},
    {"slide_multiple", &TireParameters::slide_multiple},
    {"longitudinal_stiffness_n", &TireParameters::longitudinal_stiffness},
    {"cornering_stiffness_n_rad", &TireParameters::cornering_stiffness},
    {"relaxation_length_m", &TireParameters::relaxation_length},
    {"reference_load_n", &TireParameters::reference_load},
    {"load_sensitivity_per_n", &TireParameters::load_sensitivity_per_n},
    {"wet_grip_loss", &TireParameters::wet_grip_loss},
    {"optimum_road_temperature_k", &TireParameters::optimum_road_temperature},
    {"temperature_sensitivity_per_k2", &TireParameters::temperature_sensitivity_per_k2}
};

TireParameters tire(const Json& section, const std::string& location) {
    TireParameters parameters{};
    for (const auto& [name, member] : tire_fields) {
        try {
            parameters.*member = field(section, name);
        } catch (const std::invalid_argument& error) {
            throw std::invalid_argument(location + "." + name + ": " + error.what());
        }
    }
    return parameters;
}

AxleTires tire_set(const Json& section, const std::string& location, bool axle_blocks_required) {
    const auto* front = section.find("front");
    const auto* rear = section.find("rear");
    if (!axle_blocks_required) {
        if (front) {
            throw std::invalid_argument(location + ".front: axle tire block requires schema gt3-car/2");
        }
        if (rear) {
            throw std::invalid_argument(location + ".rear: axle tire block requires schema gt3-car/2");
        }
        const auto shared = tire(section, location);
        return {shared, shared};
    }
    if (!front || !rear) {
        if (!front && !rear) {
            for (const auto& entry : tire_fields) {
                if (section.find(entry.first)) {
                    throw std::invalid_argument(location + ".front: gt3-car/2 requires front and rear axle blocks, found flat tire field " +
                                                entry.first);
                }
            }
        }
        if (!front) {
            throw std::invalid_argument(location + ".front: missing axle tire block (gt3-car/2 requires front and rear)");
        }
        throw std::invalid_argument(location + ".rear: missing axle tire block (gt3-car/2 requires front and rear)");
    }
    for (const auto& entry : tire_fields) {
        if (section.find(entry.first)) {
            throw std::invalid_argument(location + ".front: flat tire field " + entry.first + " mixed with axle blocks");
        }
    }
    return {tire(*front, location + ".front"), tire(*rear, location + ".rear")};
}

void check_positive(std::initializer_list<double> values) {
    for (double x : values) {
        if (!std::isfinite(x) || x <= 0.0) {
            throw std::invalid_argument("car parameter must be finite and positive");
        }
    }
}

void check_positive(double x, const std::string& location) {
    if (!std::isfinite(x) || x <= 0.0) {
        throw std::invalid_argument(location + ": car parameter must be finite and positive");
    }
}

void check_range(double x, double min, double max) {
    if (!(x >= min && x <= max)) {
        throw std::invalid_argument("car parameter outside physical range");
    }
}

void check_range(double x, double min, double max, const std::string& location) {
    if (!(x >= min && x <= max)) {
        throw std::invalid_argument(location + ": car parameter outside physical range");
    }
}

}

CarParameters load_car_parameters(const std::filesystem::path& path) {
    const auto data = read_json(path);
    bool axle_blocks_required = false;
    if (const auto* schema = data.find("schema")) {
        const auto* version = std::get_if<std::string>(&schema->value);
        if (!version) {
            throw std::invalid_argument(path.string() + ": schema must be a string, expected gt3-car/2");
        }
        if (*version != "gt3-car/2") {
            throw std::invalid_argument(path.string() + ": unsupported car schema \"" + *version + "\", expected gt3-car/2");
        }
        axle_blocks_required = true;
    }
    const auto& p = data.at("powertrain");
    std::vector<TorquePoint> curve;
    for (const auto& entry : parameter(p, "torque_curve_rad_s_nm").as<Json::Array>()) {
        const auto& a = entry.as<Json::Array>();
        if (a.size() != 2) {
            throw std::invalid_argument("torque point must contain speed and torque");
        }
        curve.push_back({a[0].as<double>(), a[1].as<double>()});
    }
    std::array<double, 6> ratios{};
    const auto& ratio_values = parameter(p, "gear_ratios").as<Json::Array>();
    if (ratio_values.size() != ratios.size()) {
        throw std::invalid_argument("gearbox must have six ratios");
    }
    for (std::size_t i = 0; i < ratios.size(); ++i) {
        ratios[i] = ratio_values[i].as<double>();
    }
    const auto& tires = data.at("tires");
    const auto& a = data.at("aero");
    const auto& b = data.at("brakes");
    CarParameters car{
        parameter(data, "name").as<std::string>(), field(data, "base_mass_kg"), field(data, "wheelbase_m"),
        field(data, "front_mass_fraction"), field(data, "cg_height_m"), field(data, "roll_inertia_kg_m2"),
        field(data, "pitch_inertia_kg_m2"), field(data, "yaw_inertia_kg_m2"), field(data, "body_width_m"),
        field(data, "front_overhang_m"), field(data, "rear_overhang_m"), field(data, "rolling_resistance"),
        field(data, "steering_limit_rad"), field(data, "steering_rate_rad_s"), axle(data.at("front_axle")),
        axle(data.at("rear_axle")), tire_set(tires.at("dry"), "tires.dry", axle_blocks_required),
        tire_set(tires.at("wet"), "tires.wet", axle_blocks_required),
        {std::move(curve), ratios, field(p, "peak_power_w"), field(p, "redline_rad_s"), field(p, "idle_speed_rad_s"),
         field(p, "launch_speed_rad_s"), field(p, "engine_inertia_kg_m2"), field(p, "final_drive"), field(p, "efficiency"),
         field(p, "shift_seconds"), field(p, "clutch_capacity_nm"), field(p, "differential_preload_nm"),
         field(p, "differential_ramp"), field(p, "differential_viscosity_nm_s_rad"), field(p, "fuel_per_joule_kg_j")},
        {field(a, "drag_area_m2"), field(a, "front_downforce_area_m2"), field(a, "rear_downforce_area_m2")},
        {field(b, "total_torque_nm"), parameter(b, "abs_enabled").as<bool>()}
    };
    validate_car_parameters(car);
    return car;
}

void validate_car_parameters(const CarParameters& c) {
    check_positive({c.base_mass, c.wheelbase, c.cg_height, c.roll_inertia, c.pitch_inertia, c.yaw_inertia,
                    c.body_width, c.front_overhang, c.rear_overhang, c.steering_rate, c.brakes.total_torque,
                    c.aero.drag_area, c.aero.front_downforce_area, c.aero.rear_downforce_area});
    check_range(c.front_mass_fraction, 0.15, 0.85);
    check_range(c.rolling_resistance, 0.0, 0.1);
    check_range(c.steering_limit, 0.01, pi / 3.0);
    for (const auto* a : {&c.front, &c.rear}) {
        check_positive({a->track_width, a->wheel_radius, a->wheel_inertia, a->spring_rate});
        check_range(a->anti_roll_stiffness, 0.0, 1e6);
    }
    const std::pair<const TireParameters*, const char*> tires[] = {
        {&c.dry_tire.front, "tires.dry.front"},
        {&c.dry_tire.rear, "tires.dry.rear"},
        {&c.wet_tire.front, "tires.wet.front"},
        {&c.wet_tire.rear, "tires.wet.rear"},
    };
    for (const auto& [t, location] : tires) {
        const std::string prefix = std::string(location) + ".";
        check_positive(t->mu_peak, prefix + "mu_peak");
        check_positive(t->peak_slip_ratio, prefix + "peak_slip_ratio");
        check_positive(t->longitudinal_stiffness, prefix + "longitudinal_stiffness_n");
        check_positive(t->cornering_stiffness, prefix + "cornering_stiffness_n_rad");
        check_positive(t->relaxation_length, prefix + "relaxation_length_m");
        check_positive(t->reference_load, prefix + "reference_load_n");
        check_positive(t->optimum_road_temperature, prefix + "optimum_road_temperature_k");
        check_range(t->peak_slip_angle, 0.001, pi / 3.0, prefix + "peak_slip_angle_rad");
        check_range(t->slide_ratio, 0.01, 1.0, prefix + "slide_ratio");
        check_range(t->slide_multiple, 1.001, 100.0, prefix + "slide_multiple");
        if (!(t->load_sensitivity_per_n >= -0.001 && t->load_sensitivity_per_n < 0.0)) {
            throw std::invalid_argument(prefix + "load_sensitivity_per_n: value must be in [-0.001, 0)");
        }
        check_range(t->wet_grip_loss, 0.0, 0.95, prefix + "wet_grip_loss");
        check_range(t->temperature_sensitivity_per_k2, 0.0, 0.01, prefix + "temperature_sensitivity_per_k2");
    }
    const auto& p = c.powertrain;
    check_positive({p.peak_power, p.idle_speed, p.engine_inertia, p.final_drive, p.clutch_capacity,
                    p.fuel_per_joule});
    check_range(p.efficiency, 0.01, 1.0);
    check_range(p.shift_seconds, step_seconds, 2.0);
    check_range(p.differential_ramp, 0.0, 1.0);
    check_range(p.differential_preload, 0.0, 1000.0);
    check_range(p.differential_viscosity, 0.0, 1000.0);
    if (!(std::isfinite(p.redline) && p.redline > p.launch_speed && p.launch_speed > p.idle_speed) ||
        p.torque_curve.size() < 2 || p.torque_curve.front().speed > p.idle_speed ||
        p.torque_curve.back().speed < p.redline) {
        throw std::invalid_argument("invalid engine speed range");
    }
    double prev_speed = -1.0;
    for (const auto& point : p.torque_curve) {
        if (!(std::isfinite(point.speed) && point.speed >= 0.0 && point.speed > prev_speed &&
              std::isfinite(point.torque) && point.torque >= 0.0)) {
            throw std::invalid_argument("invalid engine torque curve");
        }
        prev_speed = point.speed;
    }
    for (std::size_t i = 0; i < p.ratios.size(); ++i) {
        check_positive({p.ratios[i]});
        if (i != 0 && p.ratios[i] >= p.ratios[i - 1]) {
            throw std::invalid_argument("gear ratios must be decreasing");
        }
    }
}

TuningSchema::TuningSchema(std::array<TuningRange, 10> ranges, double maximum_rake)
    : ranges_(std::move(ranges)), maximum_rake_(maximum_rake) {}

Tuning TuningSchema::defaults() const {
    Tuning result{};
    for (const auto& range : ranges_) {
        result.*(range.member) = range.default_value;
    }
    return result;
}

std::vector<std::string> TuningSchema::validate(const Tuning& tuning) const {
    std::vector<std::string> errors;
    for (const auto& range : ranges_) {
        const auto v = tuning.*(range.member);
        if (!(v >= range.minimum && v <= range.maximum)) {
            errors.emplace_back(range.name);
        }
    }
    if (std::abs(tuning.rear_ride_height - tuning.front_ride_height) > maximum_rake_) {
        errors.emplace_back("maximum_absolute_rake_m");
    }
    return errors;
}

TuningSchema load_tuning_schema(const std::filesystem::path& path) {
    const auto data = read_json(path);
    const auto& parameters = data.at("parameters");
    std::array<TuningRange, 10> ranges{{
        {"rear_wing_rad", &Tuning::rear_wing, 0, 0, 0},
        {"front_ride_height_m", &Tuning::front_ride_height, 0, 0, 0},
        {"rear_ride_height_m", &Tuning::rear_ride_height, 0, 0, 0},
        {"spring_scale", &Tuning::spring_scale, 0, 0, 0},
        {"front_anti_roll_scale", &Tuning::front_anti_roll_scale, 0, 0, 0},
        {"rear_anti_roll_scale", &Tuning::rear_anti_roll_scale, 0, 0, 0},
        {"differential_scale", &Tuning::differential_scale, 0, 0, 0},
        {"front_brake_bias", &Tuning::front_brake_bias, 0, 0, 0},
        {"tire_pressure_pa", &Tuning::tire_pressure, 0, 0, 0},
        {"fuel_mass_kg", &Tuning::fuel_mass, 0, 0, 0}
    }};
    if (parameters.as<Json::Object>().size() != ranges.size()) {
        throw std::invalid_argument("unexpected tuning schema fields");
    }
    for (auto& range : ranges) {
        const auto& entry = parameters.at(range.name);
        range.minimum = entry.number("minimum");
        range.maximum = entry.number("maximum");
        range.default_value = entry.number("default");
        if (!(range.minimum <= range.default_value && range.default_value <= range.maximum)) {
            throw std::invalid_argument(std::string("invalid tuning limits: ") + range.name);
        }
    }
    const double rake = data.number("maximum_absolute_rake_m");
    if (rake < 0.0) {
        throw std::invalid_argument("negative maximum rake");
    }
    TuningSchema result(ranges, rake);
    if (!result.validate(result.defaults()).empty()) {
        throw std::invalid_argument("invalid default tuning combination");
    }
    return result;
}

Tuning load_tuning(const std::filesystem::path& path, const TuningSchema& schema) {
    const auto data = read_json(path);
    Tuning result = schema.defaults();
    for (const auto& entry : data.as<Json::Object>()) {
        const auto found = std::find_if(schema.ranges().begin(), schema.ranges().end(), [&](const auto& range) {
            return entry.first == range.name;
        });
        if (found == schema.ranges().end()) {
            throw std::invalid_argument("unknown tuning: " + entry.first);
        }
        result.*(found->member) = entry.second.as<double>();
    }
    const auto errors = schema.validate(result);
    if (!errors.empty()) {
        throw std::invalid_argument("invalid tuning: " + errors.front());
    }
    return result;
}

TrackDefinition load_track_definition(const std::filesystem::path& path) {
    const auto data = read_json(path);
    TrackDefinition track;
    track.road_mu = data.number("road_mu");
    track.shoulder_mu_scale = data.number("shoulder_mu_scale");
    track.start_finish_s = data.number("start_finish_s_m");
    for (const auto& node : data.at("centerline").as<Json::Array>()) {
        const auto& p = node.at("position_m").as<Json::Array>();
        if (p.size() != 3) {
            throw std::invalid_argument("track position must have three coordinates");
        }
        track.centerline.push_back({{p[0].as<double>(), p[1].as<double>(), p[2].as<double>()},
                                    node.number("left_width_m"), node.number("right_width_m"), node.number("bank_rad"),
                                    node.number("left_shoulder_m"), node.number("right_shoulder_m")});
    }
    for (const auto& zone : data.at("surfaces").as<Json::Array>()) {
        track.surfaces.push_back({zone.number("from_s_m"), zone.number("to_s_m"), zone.number("mu")});
    }
    for (const auto& gate : data.at("checkpoints_s_m").as<Json::Array>()) {
        track.checkpoints_s.push_back(gate.as<double>());
    }
    return track;
}

}
