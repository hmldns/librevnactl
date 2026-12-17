// Extracted and adapted from jankae/LibreVNA (GPL-3.0)
// Original: Software/PC_Application/LibreVNA-GUI/Calibration/calstandard.cpp & calkit.cpp
#include "calkit.h"
#include "util.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <stdexcept>

namespace librevna_math {

namespace {

std::string toLower(std::string s) {
    for (auto &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    return s;
}

}  // namespace

std::string standardTypeToString(StandardType type) {
    switch (type) {
        case StandardType::Open: return "Open";
        case StandardType::Short: return "Short";
        case StandardType::Load: return "Load";
        case StandardType::Reflect: return "Reflect";
        case StandardType::Through: return "Through";
        case StandardType::Line: return "Line";
    }
    return "Open";
}

StandardType standardTypeFromString(const std::string &name) {
    auto low = toLower(name);
    if (low == "open") return StandardType::Open;
    if (low == "short") return StandardType::Short;
    if (low == "load") return StandardType::Load;
    if (low == "reflect") return StandardType::Reflect;
    if (low == "through") return StandardType::Through;
    if (low == "line") return StandardType::Line;
    throw std::runtime_error("Unknown calibration standard type: " + name);
}

CalStandard::CalStandard(StandardType type, std::string name, uint64_t id)
    : m_type(type), m_name(std::move(name)), m_id(id != 0 ? id : util::randomU64()) {}

double CalStandard::minFrequency() const {
    if (m_touchstone.has_value()) {
        return m_touchstone->minFreq();
    }
    return 0.0;
}

double CalStandard::maxFrequency() const {
    if (m_touchstone.has_value()) {
        return m_touchstone->maxFreq();
    }
    return std::numeric_limits<double>::max();
}

std::complex<double> CalStandard::toS11(double /*freq*/) const {
    return std::complex<double>(std::numeric_limits<double>::quiet_NaN(),
                                std::numeric_limits<double>::quiet_NaN());
}

Sparam CalStandard::toSparam(double /*freq*/) const {
    double nan = std::numeric_limits<double>::quiet_NaN();
    return Sparam(Complex(nan, nan), Complex(nan, nan), Complex(nan, nan), Complex(nan, nan));
}

nlohmann::json CalStandard::toJSON() const {
    nlohmann::json j;
    j["name"] = m_name;
    j["id"] = m_id;
    if (m_touchstone.has_value()) {
        j["touchstone"] = m_touchstone->toJSON();
    }
    return j;
}

void CalStandard::fromJSON(const nlohmann::json &j) {
    m_name = j.value("name", std::string(""));
    m_id = j.value("id", static_cast<uint64_t>(0));
    if (m_id == 0) {
        m_id = util::randomU64();
    }
    if (j.contains("touchstone") && j["touchstone"].is_object()) {
        Touchstone ts;
        ts.fromJSON(j["touchstone"]);
        m_touchstone = std::move(ts);
    } else {
        m_touchstone.reset();
    }
}

std::unique_ptr<CalStandard> CalStandard::createFromJSON(const nlohmann::json &entry) {
    auto type = standardTypeFromString(entry.at("type").get<std::string>());
    const auto &params = entry.at("params");
    std::unique_ptr<CalStandard> std_obj;
    switch (type) {
        case StandardType::Open: std_obj = std::make_unique<OpenStandard>(); break;
        case StandardType::Short: std_obj = std::make_unique<ShortStandard>(); break;
        case StandardType::Load: std_obj = std::make_unique<LoadStandard>(); break;
        case StandardType::Reflect: std_obj = std::make_unique<ReflectStandard>(); break;
        case StandardType::Through: std_obj = std::make_unique<ThroughStandard>(); break;
        case StandardType::Line: std_obj = std::make_unique<LineStandard>(); break;
    }
    std_obj->fromJSON(params);
    return std_obj;
}

// -- OpenStandard ------------------------------------------------------------------------

OpenStandard::OpenStandard(std::string name, double z0, double delay_ps, double loss_Gohm_s,
                           double c0, double c1, double c2, double c3, uint64_t id)
    : CalStandard(StandardType::Open, std::move(name), id),
      Z0(z0), delay(delay_ps), loss(loss_Gohm_s), C0(c0), C1(c1), C2(c2), C3(c3) {}

std::complex<double> OpenStandard::toS11(double freq) const {
    if (m_touchstone.has_value()) {
        return m_touchstone->interpolate(freq).S[0];
    }
    double C_fringing = C0 * 1e-15 + C1 * 1e-27 * freq + C2 * 1e-36 * freq * freq
                        + C3 * 1e-45 * freq * freq * freq;
    std::complex<double> Gamma_T(1.0, 0.0);
    if (C_fringing != 0.0 && freq > 0.0) {
        std::complex<double> Z_open(0.0, -1.0 / (2.0 * M_PI * freq * C_fringing));
        Gamma_T = (Z_open - 50.0) / (Z_open + 50.0);
    }
    return util::addTransmissionLine(Gamma_T, Z0, delay * 1e-12, loss * 1e9, freq);
}

nlohmann::json OpenStandard::toJSON() const {
    auto j = CalStandard::toJSON();
    j["Z0"] = Z0;
    j["delay"] = delay;
    j["loss"] = loss;
    j["C0"] = C0;
    j["C1"] = C1;
    j["C2"] = C2;
    j["C3"] = C3;
    return j;
}

void OpenStandard::fromJSON(const nlohmann::json &j) {
    CalStandard::fromJSON(j);
    Z0 = j.value("Z0", 50.0);
    delay = j.value("delay", 0.0);
    loss = j.value("loss", 0.0);
    C0 = j.value("C0", 0.0);
    C1 = j.value("C1", 0.0);
    C2 = j.value("C2", 0.0);
    C3 = j.value("C3", 0.0);
}

// -- ShortStandard -----------------------------------------------------------------------

ShortStandard::ShortStandard(std::string name, double z0, double delay_ps, double loss_Gohm_s,
                             double l0, double l1, double l2, double l3, uint64_t id)
    : CalStandard(StandardType::Short, std::move(name), id),
      Z0(z0), delay(delay_ps), loss(loss_Gohm_s), L0(l0), L1(l1), L2(l2), L3(l3) {}

std::complex<double> ShortStandard::toS11(double freq) const {
    if (m_touchstone.has_value()) {
        return m_touchstone->interpolate(freq).S[0];
    }
    double L_series = L0 * 1e-12 + L1 * 1e-24 * freq + L2 * 1e-33 * freq * freq
                      + L3 * 1e-42 * freq * freq * freq;
    std::complex<double> Z_short(0.0, 2.0 * M_PI * freq * L_series);
    auto Gamma_T = (Z_short - 50.0) / (Z_short + 50.0);
    return util::addTransmissionLine(Gamma_T, Z0, delay * 1e-12, loss * 1e9, freq);
}

nlohmann::json ShortStandard::toJSON() const {
    auto j = CalStandard::toJSON();
    j["Z0"] = Z0;
    j["delay"] = delay;
    j["loss"] = loss;
    j["L0"] = L0;
    j["L1"] = L1;
    j["L2"] = L2;
    j["L3"] = L3;
    return j;
}

void ShortStandard::fromJSON(const nlohmann::json &j) {
    CalStandard::fromJSON(j);
    Z0 = j.value("Z0", 50.0);
    delay = j.value("delay", 0.0);
    loss = j.value("loss", 0.0);
    L0 = j.value("L0", 0.0);
    L1 = j.value("L1", 0.0);
    L2 = j.value("L2", 0.0);
    L3 = j.value("L3", 0.0);
}

// -- LoadStandard ------------------------------------------------------------------------

LoadStandard::LoadStandard(std::string name, double z0, double delay_ps, double loss_Gohm_s,
                           double res, double c_parallel_F, double l_series_H, bool c_first,
                           uint64_t id)
    : CalStandard(StandardType::Load, std::move(name), id),
      Z0(z0), delay(delay_ps), loss(loss_Gohm_s), resistance(res),
      Cparallel(c_parallel_F), Lseries(l_series_H), Cfirst(c_first) {}

std::complex<double> LoadStandard::toS11(double freq) const {
    if (m_touchstone.has_value()) {
        return m_touchstone->interpolate(freq).S[0];
    }
    std::complex<double> Z(resistance, 0.0);
    double w = 2.0 * M_PI * freq;
    if (Cfirst) {
        Z += std::complex<double>(0.0, w * Lseries);
        if (Cparallel > 0.0 && w > 0.0) {
            std::complex<double> Z_c(0.0, -1.0 / (w * Cparallel));
            Z = (Z * Z_c) / (Z + Z_c);
        }
    } else {
        if (Cparallel > 0.0 && w > 0.0) {
            std::complex<double> Z_c(0.0, -1.0 / (w * Cparallel));
            Z = (Z * Z_c) / (Z + Z_c);
        }
        Z += std::complex<double>(0.0, w * Lseries);
    }
    auto Gamma_T = (Z - 50.0) / (Z + 50.0);
    return util::addTransmissionLine(Gamma_T, Z0, delay * 1e-12, loss * 1e9, freq);
}

nlohmann::json LoadStandard::toJSON() const {
    auto j = CalStandard::toJSON();
    j["Z0"] = Z0;
    j["delay"] = delay;
    j["loss"] = loss;
    j["resistance"] = resistance;
    j["Cparallel"] = Cparallel;
    j["Lseries"] = Lseries;
    j["Cfirst"] = Cfirst;
    return j;
}

void LoadStandard::fromJSON(const nlohmann::json &j) {
    CalStandard::fromJSON(j);
    Z0 = j.value("Z0", 50.0);
    delay = j.value("delay", 0.0);
    loss = j.value("loss", 0.0);
    resistance = j.value("resistance", 0.0);
    Cparallel = j.value("Cparallel", 0.0);
    Lseries = j.value("Lseries", 0.0);
    Cfirst = j.value("Cfirst", true);
}

// -- ReflectStandard ---------------------------------------------------------------------

ReflectStandard::ReflectStandard(std::string name, bool is_short, uint64_t id)
    : CalStandard(StandardType::Reflect, std::move(name), id), isShort(is_short) {}

nlohmann::json ReflectStandard::toJSON() const {
    auto j = CalStandard::toJSON();
    j["isShort"] = isShort;
    return j;
}

void ReflectStandard::fromJSON(const nlohmann::json &j) {
    CalStandard::fromJSON(j);
    isShort = j.value("isShort", true);
}

// -- ThroughStandard ---------------------------------------------------------------------

ThroughStandard::ThroughStandard(std::string name, double z0, double delay_ps, double loss_Gohm_s, uint64_t id)
    : CalStandard(StandardType::Through, std::move(name), id),
      Z0(z0), delay(delay_ps), loss(loss_Gohm_s) {}

Sparam ThroughStandard::toSparam(double freq) const {
    if (m_touchstone.has_value()) {
        auto interp = m_touchstone->interpolate(freq).S;
        return Sparam(interp[0], interp[1], interp[2], interp[3]);
    }
    if (delay == 0.0 && loss == 0.0 && Z0 == 50.0) {
        return Sparam(0.0, 1.0, 1.0, 0.0);
    }
    double offset_delay = delay * 1e-12;
    double offset_loss = loss * 1e9;
    double w = 2.0 * M_PI * freq;
    double f_sqrt = std::sqrt(std::max(0.0, freq) / 1e9);

    double loss_term = (w > 0.0 && offset_loss != 0.0) ? (offset_loss / (2.0 * w)) * f_sqrt : 0.0;
    std::complex<double> Z_c(Z0 + loss_term, -loss_term);
    double alpha_l = (offset_loss * offset_delay / (2.0 * Z0)) * f_sqrt;
    std::complex<double> gamma_l(alpha_l, w * offset_delay + alpha_l);

    std::complex<double> Z_r(50.0, 0.0);
    auto Gamma = (Z_c - Z_r) / (Z_c + Z_r);
    auto p = std::exp(-gamma_l);
    auto p2 = p * p;
    auto denom = 1.0 - p2 * Gamma * Gamma;
    auto S11 = Gamma * (1.0 - p2) / denom;
    auto S21 = p * (1.0 - Gamma * Gamma) / denom;
    return Sparam(S11, S21, S21, S11);
}

nlohmann::json ThroughStandard::toJSON() const {
    auto j = CalStandard::toJSON();
    j["Z0"] = Z0;
    j["delay"] = delay;
    j["loss"] = loss;
    return j;
}

void ThroughStandard::fromJSON(const nlohmann::json &j) {
    CalStandard::fromJSON(j);
    Z0 = j.value("Z0", 50.0);
    delay = j.value("delay", 0.0);
    loss = j.value("loss", 0.0);
}

// -- LineStandard ------------------------------------------------------------------------

LineStandard::LineStandard(std::string name, double delay_s, double z0, uint64_t id)
    : CalStandard(StandardType::Line, std::move(name), id), Z0(z0), delay(delay_s) {}

double LineStandard::minFrequency() const {
    if (delay <= 0.0) return 0.0;
    return (20.0 / 360.0) / delay;
}

double LineStandard::maxFrequency() const {
    if (delay <= 0.0) return std::numeric_limits<double>::max();
    return (160.0 / 360.0) / delay;
}

nlohmann::json LineStandard::toJSON() const {
    auto j = CalStandard::toJSON();
    j["delay"] = delay;
    return j;
}

void LineStandard::fromJSON(const nlohmann::json &j) {
    CalStandard::fromJSON(j);
    delay = j.value("delay", 0.0);
}

// -- Calkit ------------------------------------------------------------------------------

Calkit::Calkit() = default;

Calkit Calkit::makeDefault() {
    Calkit kit;
    kit.manufacturer = "LibreVNA";
    kit.description = "Default calibration kit with ideal standards";
    kit.serialnumber = "";
    kit.addStandard(std::make_unique<OpenStandard>());
    kit.addStandard(std::make_unique<ShortStandard>());
    kit.addStandard(std::make_unique<LoadStandard>());
    kit.addStandard(std::make_unique<ThroughStandard>());
    return kit;
}

void Calkit::clear() {
    m_standards.clear();
}

void Calkit::addStandard(std::unique_ptr<CalStandard> standard) {
    for (const auto &existing : m_standards) {
        if (existing->id() == standard->id()) {
            throw std::runtime_error("Duplicate calibration standard ID in calkit");
        }
    }
    m_standards.push_back(std::move(standard));
}

const CalStandard *Calkit::findById(uint64_t id) const {
    for (const auto &s : m_standards) {
        if (s->id() == id) return s.get();
    }
    return nullptr;
}

const CalStandard *Calkit::findFirstByType(StandardType type) const {
    for (const auto &s : m_standards) {
        if (s->type() == type) return s.get();
    }
    return nullptr;
}

nlohmann::json Calkit::toJSON() const {
    nlohmann::json j;
    j["Manufacturer"] = manufacturer;
    j["Serialnumber"] = serialnumber;
    j["Description"] = description;
    j["version"] = version;
    nlohmann::json stds = nlohmann::json::array();
    for (const auto &s : m_standards) {
        stds.push_back({
            {"type", standardTypeToString(s->type())},
            {"params", s->toJSON()},
        });
    }
    j["standards"] = std::move(stds);
    return j;
}

void Calkit::fromJSON(const nlohmann::json &j) {
    clear();
    manufacturer = j.value("Manufacturer", std::string(""));
    serialnumber = j.value("Serialnumber", std::string(""));
    description = j.value("Description", std::string(""));
    if (j.contains("version") && j["version"].is_string()) {
        version = j["version"].get<std::string>();
    }
    if (j.contains("standards") && j["standards"].is_array()) {
        for (const auto &entry : j["standards"]) {
            addStandard(CalStandard::createFromJSON(entry));
        }
    }
}

}  // namespace librevna_math
