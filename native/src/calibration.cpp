// Extracted and adapted from jankae/LibreVNA (GPL-3.0)
// Original: Software/PC_Application/LibreVNA-GUI/Calibration/calibration.cpp & calibrationmeasurement.cpp
#include "calibration.h"
#include "util.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <limits>
#include <stdexcept>

namespace librevna_math {

namespace {

std::string toLower(std::string s) {
    for (auto &c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    return s;
}

}  // namespace

std::string calTypeToString(CalType t) {
    switch (t) {
        case CalType::None: return "None";
        case CalType::OSL: return "OSL";
        case CalType::SOLT: return "SOLT";
        case CalType::SOLTwithoutRxMatch: return "SOLTwithoutRxMatch";
        case CalType::ThroughNormalization: return "ThroughNormalization";
        case CalType::TRL: return "TRL";
        case CalType::SOLR: return "SOLR";
    }
    return "None";
}

CalType calTypeFromString(const std::string &s) {
    if (s == "None" || s.empty()) return CalType::None;
    if (s == "OSL") return CalType::OSL;
    if (s == "SOLT") return CalType::SOLT;
    if (s == "SOLTwithoutRxMatch") return CalType::SOLTwithoutRxMatch;
    if (s == "ThroughNormalization") return CalType::ThroughNormalization;
    if (s == "TRL") return CalType::TRL;
    auto low = toLower(s);
    if (low == "solr" || low == "unknownthrough" || low == "unknown_through" || low == "unknown through") {
        return CalType::SOLR;
    }
    throw std::runtime_error("Unknown calibration type: " + s);
}

std::string measTypeToString(MeasType t) {
    switch (t) {
        case MeasType::Open: return "Open";
        case MeasType::Short: return "Short";
        case MeasType::Load: return "Load";
        case MeasType::SlidingLoad: return "SlidingLoad";
        case MeasType::Reflect: return "Reflect";
        case MeasType::Through: return "Through";
        case MeasType::Line: return "Line";
        case MeasType::Isolation: return "Isolation";
    }
    return "Open";
}

MeasType measTypeFromString(const std::string &s) {
    auto low = toLower(s);
    if (low == "open") return MeasType::Open;
    if (low == "short") return MeasType::Short;
    if (low == "load") return MeasType::Load;
    if (low == "slidingload") return MeasType::SlidingLoad;
    if (low == "reflect") return MeasType::Reflect;
    if (low == "through") return MeasType::Through;
    if (low == "line") return MeasType::Line;
    if (low == "isolation") return MeasType::Isolation;
    throw std::runtime_error("Unknown calibration measurement type: " + s);
}

std::string interpolationTypeToString(InterpolationType t) {
    switch (t) {
        case InterpolationType::NoCalibration: return "none";
        case InterpolationType::Unchanged: return "exact";
        case InterpolationType::Exact: return "exact";
        case InterpolationType::Interpolate: return "interpolated";
        case InterpolationType::Extrapolate: return "extrapolated";
    }
    return "none";
}

// -- CalMeasurement ----------------------------------------------------------------------

bool CalMeasurement::isOnePort() const {
    return type == MeasType::Open || type == MeasType::Short || type == MeasType::Load
           || type == MeasType::SlidingLoad || type == MeasType::Reflect;
}

bool CalMeasurement::isTwoPort() const {
    return type == MeasType::Through || type == MeasType::Line;
}

size_t CalMeasurement::numPoints() const {
    if (isOnePort()) return oneport_points.size();
    if (isTwoPort()) return twoport_points.size();
    return isolation_points.size();
}

double CalMeasurement::minFreq() const {
    if (isOnePort()) return oneport_points.empty() ? 0.0 : oneport_points.front().frequency;
    if (isTwoPort()) return twoport_points.empty() ? 0.0 : twoport_points.front().frequency;
    return isolation_points.empty() ? 0.0 : isolation_points.front().frequency;
}

double CalMeasurement::maxFreq() const {
    if (isOnePort()) return oneport_points.empty() ? 0.0 : oneport_points.back().frequency;
    if (isTwoPort()) return twoport_points.empty() ? 0.0 : twoport_points.back().frequency;
    return isolation_points.empty() ? 0.0 : isolation_points.back().frequency;
}

std::complex<double> CalMeasurement::getMeasuredOnePort(double freq) const {
    if (oneport_points.empty() || freq < oneport_points.front().frequency || freq > oneport_points.back().frequency) {
        double nan = std::numeric_limits<double>::quiet_NaN();
        return {nan, nan};
    }
    auto interp = util::interpolate<OnePortDatapoint, double>(
        oneport_points, freq, [](const OnePortDatapoint &p) { return p.frequency; });
    return interp.value;
}

Sparam CalMeasurement::getMeasuredTwoPort(double freq) const {
    if (twoport_points.empty() || freq < twoport_points.front().frequency || freq > twoport_points.back().frequency) {
        return Sparam(2);
    }
    auto interp = util::interpolate<TwoPortDatapoint, double>(
        twoport_points, freq, [](const TwoPortDatapoint &p) { return p.frequency; });
    return interp.S;
}

std::complex<double> CalMeasurement::getMeasuredIsolation(double freq, unsigned int pRcv, unsigned int pSrc) const {
    if (isolation_points.empty() || freq < isolation_points.front().frequency || freq > isolation_points.back().frequency) {
        double nan = std::numeric_limits<double>::quiet_NaN();
        return {nan, nan};
    }
    auto it = std::lower_bound(isolation_points.begin(), isolation_points.end(), freq,
                               [](const IsolationDatapoint &lhs, double rhs) { return lhs.frequency < rhs; });
    auto grab = [&](const IsolationDatapoint &dp) -> std::complex<double> {
        if (pRcv == 0 || pSrc == 0 || pRcv > dp.S.size() || pSrc > dp.S[pRcv - 1].size()) {
            return {0.0, 0.0};
        }
        return dp.S[pRcv - 1][pSrc - 1];
    };
    if (it == isolation_points.begin()) return grab(isolation_points.front());
    if (it == isolation_points.end()) return grab(isolation_points.back());
    const auto &high = *it;
    const auto &low = *std::prev(it);
    double denom = high.frequency - low.frequency;
    double alpha = denom == 0.0 ? 0.0 : (freq - low.frequency) / denom;
    return grab(low) * (1.0 - alpha) + grab(high) * alpha;
}

nlohmann::json CalMeasurement::toJSON() const {
    nlohmann::json data;
    if (standard_id != 0) {
        data["standard"] = standard_id;
    }
    data["timestamp"] = timestamp;

    nlohmann::json pts = nlohmann::json::array();
    if (isOnePort()) {
        data["port"] = port;
        for (const auto &p : oneport_points) {
            pts.push_back({
                {"frequency", p.frequency},
                {"real", p.value.real()},
                {"imag", p.value.imag()},
            });
        }
    } else if (isTwoPort()) {
        data["port1"] = port1;
        data["port2"] = port2;
        data["reverseStandard"] = reverseStandard;
        for (const auto &p : twoport_points) {
            pts.push_back({
                {"frequency", p.frequency},
                {"Sparam", p.S.toJSON()},
            });
        }
    } else {
        for (const auto &p : isolation_points) {
            nlohmann::json mat = nlohmann::json::array();
            for (const auto &row : p.S) {
                nlohmann::json jrow = nlohmann::json::array();
                for (const auto &c : row) {
                    jrow.push_back({{"real", c.real()}, {"imag", c.imag()}});
                }
                mat.push_back(std::move(jrow));
            }
            pts.push_back({
                {"frequency", p.frequency},
                {"S", std::move(mat)},
            });
        }
    }
    data["points"] = std::move(pts);

    return {
        {"type", measTypeToString(type)},
        {"data", std::move(data)},
    };
}

CalMeasurement CalMeasurement::fromJSON(const nlohmann::json &entry) {
    CalMeasurement m;
    m.type = measTypeFromString(entry.at("type").get<std::string>());
    const auto &data = entry.at("data");
    m.standard_id = data.value("standard", static_cast<uint64_t>(0));
    m.timestamp = data.value("timestamp", static_cast<int64_t>(0));

    if (m.isOnePort()) {
        m.port = data.value("port", 1U);
        if (data.contains("points") && data["points"].is_array()) {
            m.oneport_points.reserve(data["points"].size());
            for (const auto &jp : data["points"]) {
                m.oneport_points.push_back({
                    jp.value("frequency", 0.0),
                    std::complex<double>(jp.value("real", 0.0), jp.value("imag", 0.0)),
                });
            }
            std::sort(m.oneport_points.begin(), m.oneport_points.end(),
                      [](const OnePortDatapoint &a, const OnePortDatapoint &b) { return a.frequency < b.frequency; });
        }
    } else if (m.isTwoPort()) {
        m.port1 = data.value("port1", 1U);
        m.port2 = data.value("port2", 2U);
        m.reverseStandard = data.value("reverseStandard", false);
        if (data.contains("points") && data["points"].is_array()) {
            m.twoport_points.reserve(data["points"].size());
            for (const auto &jp : data["points"]) {
                TwoPortDatapoint dp;
                dp.frequency = jp.value("frequency", 0.0);
                dp.S.fromJSON(jp.at("Sparam"));
                m.twoport_points.push_back(std::move(dp));
            }
            std::sort(m.twoport_points.begin(), m.twoport_points.end(),
                      [](const TwoPortDatapoint &a, const TwoPortDatapoint &b) { return a.frequency < b.frequency; });
        }
    } else {
        if (data.contains("points") && data["points"].is_array()) {
            m.isolation_points.reserve(data["points"].size());
            for (const auto &jp : data["points"]) {
                IsolationDatapoint dp;
                dp.frequency = jp.value("frequency", 0.0);
                if (jp.contains("S") && jp["S"].is_array()) {
                    for (const auto &jrow : jp["S"]) {
                        std::vector<std::complex<double>> row;
                        for (const auto &jc : jrow) {
                            row.emplace_back(jc.value("real", 0.0), jc.value("imag", 0.0));
                        }
                        dp.S.push_back(std::move(row));
                    }
                }
                m.isolation_points.push_back(std::move(dp));
            }
            std::sort(m.isolation_points.begin(), m.isolation_points.end(),
                      [](const IsolationDatapoint &a, const IsolationDatapoint &b) { return a.frequency < b.frequency; });
        }
    }
    return m;
}

// -- ErrorTermsPoint ---------------------------------------------------------------------

ErrorTermsPoint ErrorTermsPoint::interpolate(const ErrorTermsPoint &to, double alpha) const {
    ErrorTermsPoint ret;
    ret.frequency = frequency * (1.0 - alpha) + to.frequency * alpha;
    size_t n = D.size();
    ret.D.resize(n);
    ret.R.resize(n);
    ret.S.resize(n);
    ret.L.assign(n, std::vector<std::complex<double>>(n));
    ret.T.assign(n, std::vector<std::complex<double>>(n));
    ret.I.assign(n, std::vector<std::complex<double>>(n));
    for (size_t i = 0; i < n; i++) {
        ret.D[i] = util::interpolateMagPhase(D[i], to.D[i], alpha);
        ret.R[i] = util::interpolateMagPhase(R[i], to.R[i], alpha);
        ret.S[i] = util::interpolateMagPhase(S[i], to.S[i], alpha);
        for (size_t j = 0; j < n; j++) {
            ret.L[i][j] = util::interpolateMagPhase(L[i][j], to.L[i][j], alpha);
            ret.T[i][j] = util::interpolateMagPhase(T[i][j], to.T[i][j], alpha);
            ret.I[i][j] = util::interpolateMagPhase(I[i][j], to.I[i][j], alpha);
        }
    }
    return ret;
}

// -- Calibration -------------------------------------------------------------------------

Calibration::Calibration() : m_calkit(Calkit::makeDefault()) {}

void Calibration::clearMeasurements() {
    m_measurements.clear();
    clearComputed();
}

void Calibration::clearComputed() {
    m_type = CalType::None;
    m_ports.clear();
    m_points.clear();
    m_solrThroughs.clear();
    m_isLog = false;
}

void Calibration::setMeasurement(CalMeasurement meas) {
    if (meas.type != MeasType::SlidingLoad && meas.type != MeasType::Line) {
        m_measurements.erase(
            std::remove_if(m_measurements.begin(), m_measurements.end(),
                           [&](const CalMeasurement &existing) {
                               if (existing.type != meas.type) return false;
                               if (meas.isOnePort()) return existing.port == meas.port;
                               if (meas.isTwoPort()) {
                                   return (existing.port1 == meas.port1 && existing.port2 == meas.port2)
                                          || (existing.port1 == meas.port2 && existing.port2 == meas.port1);
                               }
                               return true;  // Isolation
                           }),
            m_measurements.end());
    }
    addMeasurement(std::move(meas));
}

void Calibration::addMeasurement(CalMeasurement meas) {
    // Auto-assign default standard from calkit if omitted for standard-backed types
    if (meas.standard_id == 0 && meas.type != MeasType::SlidingLoad && meas.type != MeasType::Isolation) {
        StandardType st = StandardType::Open;
        switch (meas.type) {
            case MeasType::Open: st = StandardType::Open; break;
            case MeasType::Short: st = StandardType::Short; break;
            case MeasType::Load: st = StandardType::Load; break;
            case MeasType::Reflect: st = StandardType::Reflect; break;
            case MeasType::Through: st = StandardType::Through; break;
            case MeasType::Line: st = StandardType::Line; break;
            default: break;
        }
        if (const auto *s = m_calkit.findFirstByType(st)) {
            meas.standard_id = s->id();
        }
    }
    if (meas.isOnePort()) {
        std::sort(meas.oneport_points.begin(), meas.oneport_points.end(),
                  [](const OnePortDatapoint &a, const OnePortDatapoint &b) { return a.frequency < b.frequency; });
    } else if (meas.isTwoPort()) {
        std::sort(meas.twoport_points.begin(), meas.twoport_points.end(),
                  [](const TwoPortDatapoint &a, const TwoPortDatapoint &b) { return a.frequency < b.frequency; });
    } else {
        std::sort(meas.isolation_points.begin(), meas.isolation_points.end(),
                  [](const IsolationDatapoint &a, const IsolationDatapoint &b) { return a.frequency < b.frequency; });
    }
    m_measurements.push_back(std::move(meas));
}

const CalMeasurement *Calibration::findMeasurement(MeasType type, unsigned int p1, unsigned int p2) const {
    for (const auto &m : m_measurements) {
        if (m.type != type) continue;
        if (m.isOnePort()) {
            if (m.port == p1) return &m;
        } else if (m.isTwoPort()) {
            if (m.port1 == p1 && m.port2 == p2) return &m;
        } else {
            return &m;
        }
    }
    return nullptr;
}

std::vector<const CalMeasurement *> Calibration::findMeasurements(MeasType type, unsigned int p1, unsigned int p2) const {
    std::vector<const CalMeasurement *> out;
    for (const auto &m : m_measurements) {
        if (m.type != type) continue;
        if (m.isOnePort()) {
            if (m.port == p1) out.push_back(&m);
        } else if (m.isTwoPort()) {
            if (m.port1 == p1 && m.port2 == p2) out.push_back(&m);
        } else {
            out.push_back(&m);
        }
    }
    return out;
}

const CalStandard *Calibration::resolveStandard(const CalMeasurement &m) const {
    if (m.standard_id != 0) {
        if (const auto *s = m_calkit.findById(m.standard_id)) {
            return s;
        }
    }
    switch (m.type) {
        case MeasType::Open: return m_calkit.findFirstByType(StandardType::Open);
        case MeasType::Short: return m_calkit.findFirstByType(StandardType::Short);
        case MeasType::Load: return m_calkit.findFirstByType(StandardType::Load);
        case MeasType::Reflect: return m_calkit.findFirstByType(StandardType::Reflect);
        case MeasType::Through: return m_calkit.findFirstByType(StandardType::Through);
        case MeasType::Line: return m_calkit.findFirstByType(StandardType::Line);
        default: return nullptr;
    }
}

Calibration::GridInfo Calibration::determineGrid(CalType type, const std::vector<unsigned int> &ports) const {
    if (ports.empty()) {
        throw std::runtime_error("At least one calibration port is required");
    }
    std::vector<const CalMeasurement *> required;

    auto requireOnePort = [&](MeasType mt, unsigned int p) {
        const auto *m = findMeasurement(mt, p);
        if (!m || m->numPoints() < 2) {
            throw std::runtime_error("Missing required " + measTypeToString(mt) + " measurement for port " + std::to_string(p));
        }
        required.push_back(m);
    };

    auto requireThrough = [&](unsigned int p1, unsigned int p2) {
        const auto *mf = findMeasurement(MeasType::Through, p1, p2);
        const auto *mr = findMeasurement(MeasType::Through, p2, p1);
        const auto *m = mf ? mf : mr;
        if (!m || m->numPoints() < 2) {
            throw std::runtime_error("Missing required Through measurement between ports " + std::to_string(p1) + " and " + std::to_string(p2));
        }
        required.push_back(m);
    };

    if (type == CalType::OSL || type == CalType::SOLT || type == CalType::SOLTwithoutRxMatch || type == CalType::SOLR) {
        for (auto p : ports) {
            requireOnePort(MeasType::Open, p);
            requireOnePort(MeasType::Short, p);
            auto sliding = findMeasurements(MeasType::SlidingLoad, p);
            if (sliding.size() >= 3) {
                for (auto *sm : sliding) {
                    if (sm->numPoints() < 2) {
                        throw std::runtime_error("SlidingLoad measurement has fewer than 2 points");
                    }
                    required.push_back(sm);
                }
            } else {
                requireOnePort(MeasType::Load, p);
            }
        }
    }

    if (type == CalType::SOLT || type == CalType::SOLTwithoutRxMatch || type == CalType::ThroughNormalization || type == CalType::SOLR) {
        if (ports.size() < 2 && type != CalType::SOLT) {
            throw std::runtime_error(calTypeToString(type) + " requires at least 2 ports");
        }
        for (size_t i = 0; i < ports.size(); i++) {
            for (size_t j = i + 1; j < ports.size(); j++) {
                requireThrough(ports[i], ports[j]);
            }
        }
        if (type == CalType::SOLT || type == CalType::SOLTwithoutRxMatch || type == CalType::SOLR) {
            if (const auto *iso = findMeasurement(MeasType::Isolation)) {
                if (iso->numPoints() >= 2) {
                    required.push_back(iso);
                }
            }
        }
    }

    if (type == CalType::TRL) {
        if (ports.size() < 2) {
            throw std::runtime_error("TRL requires at least 2 ports");
        }
        for (auto p : ports) {
            requireOnePort(MeasType::Reflect, p);
        }
        for (size_t i = 0; i < ports.size(); i++) {
            for (size_t j = i + 1; j < ports.size(); j++) {
                requireThrough(ports[i], ports[j]);
                auto lf = findMeasurements(MeasType::Line, ports[i], ports[j]);
                auto lr = findMeasurements(MeasType::Line, ports[j], ports[i]);
                if (lf.empty() && lr.empty()) {
                    throw std::runtime_error("Missing required Line measurement between ports "
                                             + std::to_string(ports[i]) + " and " + std::to_string(ports[j]));
                }
                for (auto *lm : lf) required.push_back(lm);
                for (auto *lm : lr) required.push_back(lm);
            }
        }
    }

    double f_start = 0.0;
    double f_stop = std::numeric_limits<double>::max();
    double min_resolution = std::numeric_limits<double>::max();
    unsigned int log_count = 0;
    unsigned int lin_count = 0;

    // For TRL, multiple Line standards can cover sub-bands; compute Line union range per pair
    bool has_non_line = false;
    for (const auto *m : required) {
        if (m->type == MeasType::Line) continue;
        has_non_line = true;
        double m_min = m->minFreq();
        double m_max = m->maxFreq();
        // For SOLR (Unknown Through), the Through standard is unknown so do not clip grid by any calkit Through range
        if (!(type == CalType::SOLR && m->type == MeasType::Through)) {
            if (const auto *s = resolveStandard(*m)) {
                m_min = std::max(m_min, s->minFrequency());
                m_max = std::min(m_max, s->maxFrequency());
            }
        }
        if (m_min > f_start) f_start = m_min;
        if (m_max < f_stop) f_stop = m_max;

        double res = (m->numPoints() > 1) ? (m_max - m_min) / static_cast<double>(m->numPoints() - 1) : 0.0;
        if (res > 0.0 && res < min_resolution) min_resolution = res;

        // Detect linear vs log frequency spacing (matches LibreVNA hasFrequencyOverlap)
        std::vector<double> freqs;
        if (m->isOnePort()) {
            freqs.reserve(m->oneport_points.size());
            for (const auto &p : m->oneport_points) freqs.push_back(p.frequency);
        } else if (m->isTwoPort()) {
            freqs.reserve(m->twoport_points.size());
            for (const auto &p : m->twoport_points) freqs.push_back(p.frequency);
        } else {
            freqs.reserve(m->isolation_points.size());
            for (const auto &p : m->isolation_points) freqs.push_back(p.frequency);
        }
        if (freqs.size() >= 3) {
            double minDiff = std::numeric_limits<double>::max(), maxDiff = 0.0;
            double minRatio = std::numeric_limits<double>::max(), maxRatio = 0.0;
            bool valid_ratios = true;
            for (size_t k = 1; k < freqs.size(); k++) {
                double diff = freqs[k] - freqs[k - 1];
                minDiff = std::min(minDiff, diff);
                maxDiff = std::max(maxDiff, diff);
                if (freqs[k - 1] > 0.0) {
                    double ratio = freqs[k] / freqs[k - 1];
                    minRatio = std::min(minRatio, ratio);
                    maxRatio = std::max(maxRatio, ratio);
                } else {
                    valid_ratios = false;
                }
            }
            double diffSpread = maxDiff > 0.0 ? (maxDiff - minDiff) / maxDiff : 0.0;
            double ratioSpread = (valid_ratios && maxRatio > 0.0) ? (maxRatio - minRatio) / maxRatio : 1e9;
            if (ratioSpread < diffSpread) {
                log_count++;
            } else {
                lin_count++;
            }
        }
    }

    if (type == CalType::TRL) {
        // Intersect with union of usable Line frequency ranges
        for (size_t i = 0; i < ports.size(); i++) {
            for (size_t j = i + 1; j < ports.size(); j++) {
                auto lf = findMeasurements(MeasType::Line, ports[i], ports[j]);
                auto lr = findMeasurements(MeasType::Line, ports[j], ports[i]);
                double union_min = std::numeric_limits<double>::max();
                double union_max = 0.0;
                auto visit = [&](const CalMeasurement *lm) {
                    double lo = lm->minFreq();
                    double hi = lm->maxFreq();
                    if (const auto *s = resolveStandard(*lm)) {
                        lo = std::max(lo, s->minFrequency());
                        hi = std::min(hi, s->maxFrequency());
                    }
                    if (lo <= hi) {
                        union_min = std::min(union_min, lo);
                        union_max = std::max(union_max, hi);
                        double res = (lm->numPoints() > 1) ? (hi - lo) / static_cast<double>(lm->numPoints() - 1) : 0.0;
                        if (res > 0.0 && res < min_resolution) min_resolution = res;
                    }
                };
                for (auto *lm : lf) visit(lm);
                for (auto *lm : lr) visit(lm);
                f_start = std::max(f_start, union_min);
                f_stop = std::min(f_stop, union_max);
            }
        }
    }

    if (!has_non_line || f_start > f_stop) {
        throw std::runtime_error("Calibration measurements have no overlapping usable frequency range");
    }

    GridInfo grid;
    grid.f_start = f_start;
    grid.f_stop = f_stop;
    grid.is_log = (log_count > lin_count) && (f_start > 0.0);
    if (f_stop == f_start || min_resolution == std::numeric_limits<double>::max() || min_resolution <= 0.0) {
        grid.num_points = 1;
    } else {
        grid.num_points = static_cast<size_t>(std::llround((f_stop - f_start) / min_resolution)) + 1;
        if (grid.num_points < 2) grid.num_points = 2;
    }
    return grid;
}

ErrorTermsPoint Calibration::createInitializedPoint(double f, size_t nports) const {
    ErrorTermsPoint p;
    p.frequency = f;
    p.D.assign(nports, {0.0, 0.0});
    p.R.assign(nports, {1.0, 0.0});
    p.S.assign(nports, {0.0, 0.0});
    p.L.assign(nports, std::vector<std::complex<double>>(nports, {0.0, 0.0}));
    p.T.assign(nports, std::vector<std::complex<double>>(nports, {1.0, 0.0}));
    p.I.assign(nports, std::vector<std::complex<double>>(nports, {0.0, 0.0}));
    return p;
}

ErrorTermsPoint Calibration::computeOSL(double f) const {
    auto point = createInitializedPoint(f, m_ports.size());
    for (size_t i = 0; i < m_ports.size(); i++) {
        unsigned int p = m_ports[i];
        const auto *m_short = findMeasurement(MeasType::Short, p);
        const auto *m_open = findMeasurement(MeasType::Open, p);
        if (!m_short || !m_open) {
            throw std::runtime_error("Missing Open or Short measurement for port " + std::to_string(p));
        }
        const auto *s_short = resolveStandard(*m_short);
        const auto *s_open = resolveStandard(*m_open);
        auto s_m = m_short->getMeasuredOnePort(f);
        auto o_m = m_open->getMeasuredOnePort(f);
        auto s_c = s_short ? s_short->toS11(f) : Complex(-1.0, 0.0);
        auto o_c = s_open ? s_open->toS11(f) : Complex(1.0, 0.0);

        Complex l_c(0.0, 0.0);
        Complex l_m(0.0, 0.0);
        auto sliding = findMeasurements(MeasType::SlidingLoad, p);
        if (sliding.size() >= 3) {
            std::vector<Complex> vals;
            vals.reserve(sliding.size());
            for (const auto *sm : sliding) {
                auto v = sm->getMeasuredOnePort(f);
                if (std::isnan(std::abs(v))) {
                    throw std::runtime_error("Missing sliding load measurement point");
                }
                vals.push_back(v);
            }
            l_m = util::findCenterOfCircle(vals);
            l_c = {0.0, 0.0};
        } else {
            const auto *m_load = findMeasurement(MeasType::Load, p);
            if (!m_load) {
                throw std::runtime_error("Missing Load measurement for port " + std::to_string(p));
            }
            const auto *s_load = resolveStandard(*m_load);
            l_c = s_load ? s_load->toS11(f) : Complex(0.0, 0.0);
            l_m = m_load->getMeasuredOnePort(f);
        }

        auto denom = l_c * o_c * (o_m - l_m) + l_c * s_c * (l_m - s_m) + o_c * s_c * (s_m - o_m);
        point.D[i] = (l_c * o_m * (s_m * (o_c - s_c) + l_m * s_c) - l_c * o_c * l_m * s_m
                      + o_c * l_m * s_c * (s_m - o_m)) / denom;
        point.S[i] = (l_c * (o_m - s_m) + o_c * (s_m - l_m) + s_c * (l_m - o_m)) / denom;
        auto delta = (l_c * l_m * (o_m - s_m) + o_c * o_m * (s_m - l_m) + s_c * s_m * (l_m - o_m)) / denom;
        point.R[i] = point.D[i] * point.S[i] - delta;
    }
    return point;
}

ErrorTermsPoint Calibration::computeSOLT(double f) const {
    auto point = computeOSL(f);
    const auto *iso = findMeasurement(MeasType::Isolation);
    for (size_t i = 0; i < m_ports.size(); i++) {
        for (size_t j = 0; j < m_ports.size(); j++) {
            if (i == j) continue;
            unsigned int p1 = m_ports[i];
            unsigned int p2 = m_ports[j];
            const auto *tf = findMeasurement(MeasType::Through, p1, p2);
            const auto *tr = findMeasurement(MeasType::Through, p2, p1);
            Complex S11(0.0, 0.0), S21(0.0, 0.0);
            Sparam Sideal(0.0, 1.0, 1.0, 0.0);
            if (tf) {
                auto meas = tf->getMeasuredTwoPort(f);
                S11 = meas.get(1, 1);
                S21 = meas.get(2, 1);
                if (const auto *st = resolveStandard(*tf)) {
                    Sideal = st->toSparam(f);
                    if (tf->reverseStandard) Sideal.swapPorts(1, 2);
                }
            } else if (tr) {
                auto meas = tr->getMeasuredTwoPort(f);
                S11 = meas.get(2, 2);
                S21 = meas.get(1, 2);
                if (const auto *st = resolveStandard(*tr)) {
                    Sideal = st->toSparam(f);
                    if (tr->reverseStandard) Sideal.swapPorts(1, 2);
                    Sideal.swapPorts(1, 2);
                }
            } else {
                throw std::runtime_error("Missing Through measurement between ports "
                                         + std::to_string(p1) + " and " + std::to_string(p2));
            }
            Complex isolation(0.0, 0.0);
            if (iso) {
                isolation = iso->getMeasuredIsolation(f, p2, p1);
            }
            auto deltaS = Sideal.get(1, 1) * Sideal.get(2, 2) - Sideal.get(2, 1) * Sideal.get(1, 2);
            point.L[i][j] = ((S11 - point.D[i]) * (1.0 - point.S[i] * Sideal.get(1, 1))
                             - Sideal.get(1, 1) * point.R[i])
                            / ((S11 - point.D[i]) * (Sideal.get(2, 2) - point.S[i] * deltaS)
                               - deltaS * point.R[i]);
            point.T[i][j] = (S21 - isolation)
                            * (1.0 - point.S[i] * Sideal.get(1, 1) - point.L[i][j] * Sideal.get(2, 2)
                               + point.S[i] * point.L[i][j] * deltaS)
                            / Sideal.get(2, 1);
            point.I[i][j] = isolation;
        }
    }
    return point;
}

ErrorTermsPoint Calibration::computeSOLTwithoutRxMatch(double f) const {
    auto p = computeSOLT(f);
    for (auto &row : p.L) {
        std::fill(row.begin(), row.end(), Complex(0.0, 0.0));
    }
    return p;
}

ErrorTermsPoint Calibration::computeThroughNormalization(double f) const {
    auto point = createInitializedPoint(f, m_ports.size());
    for (size_t i = 0; i < m_ports.size(); i++) {
        for (size_t j = 0; j < m_ports.size(); j++) {
            if (i == j) continue;
            unsigned int p1 = m_ports[i];
            unsigned int p2 = m_ports[j];
            const auto *tf = findMeasurement(MeasType::Through, p1, p2);
            const auto *tr = findMeasurement(MeasType::Through, p2, p1);
            Complex S21(0.0, 0.0);
            Sparam Sideal(0.0, 1.0, 1.0, 0.0);
            if (tf) {
                S21 = tf->getMeasuredTwoPort(f).get(2, 1);
                if (const auto *st = resolveStandard(*tf)) {
                    Sideal = st->toSparam(f);
                    if (tf->reverseStandard) Sideal.swapPorts(1, 2);
                }
            } else if (tr) {
                S21 = tr->getMeasuredTwoPort(f).get(1, 2);
                if (const auto *st = resolveStandard(*tr)) {
                    Sideal = st->toSparam(f);
                    if (tr->reverseStandard) Sideal.swapPorts(1, 2);
                    Sideal.swapPorts(1, 2);
                }
            } else {
                throw std::runtime_error("Missing Through measurement");
            }
            point.L[i][j] = {0.0, 0.0};
            point.T[i][j] = S21 / Sideal.get(2, 1);
            point.I[i][j] = {0.0, 0.0};
        }
    }
    return point;
}

ErrorTermsPoint Calibration::computeTRL(double freq) const {
    auto point = createInitializedPoint(freq, m_ports.size());
    for (size_t i = 0; i < m_ports.size(); i++) {
        for (size_t j = 0; j < m_ports.size(); j++) {
            if (i == j) continue;
            unsigned int p1 = m_ports[i];
            unsigned int p2 = m_ports[j];
            const auto *r1 = findMeasurement(MeasType::Reflect, p1);
            const auto *r2 = findMeasurement(MeasType::Reflect, p2);
            if (!r1 || !r2) {
                throw std::runtime_error("Missing Reflect measurement for TRL");
            }
            auto isShortStd = [&](const CalMeasurement *rm) -> bool {
                const auto *st = resolveStandard(*rm);
                if (!st) throw std::runtime_error("Missing standard for Reflect measurement");
                if (st->type() == StandardType::Short) return true;
                if (st->type() == StandardType::Open) return false;
                if (st->type() == StandardType::Reflect) {
                    return static_cast<const ReflectStandard *>(st)->isShort;
                }
                throw std::runtime_error("Invalid standard type for Reflect measurement");
            };
            bool s11_short = isShortStd(r1);
            bool s22_short = isShortStd(r2);
            if (s11_short != s22_short) {
                throw std::runtime_error("TRL reflection measurements must use the same sign (both open or both short)");
            }
            bool reflectionIsNegative = s11_short;

            const auto *tf = findMeasurement(MeasType::Through, p1, p2);
            const auto *tr = findMeasurement(MeasType::Through, p2, p1);
            Sparam Sthrough(2);
            if (tf) {
                Sthrough = tf->getMeasuredTwoPort(freq);
            } else if (tr) {
                Sthrough = tr->getMeasuredTwoPort(freq);
                Sthrough.swapPorts(1, 2);
            } else {
                throw std::runtime_error("Missing Through measurement for TRL");
            }

            auto forwardLines = findMeasurements(MeasType::Line, p1, p2);
            auto reverseLines = findMeasurements(MeasType::Line, p2, p1);
            double closestRatio = std::numeric_limits<double>::max();
            bool closestReversed = false;
            const CalMeasurement *closestLine = nullptr;
            const LineStandard *closestStandard = nullptr;
            for (int dir = 0; dir < 2; dir++) {
                const auto &list = dir ? reverseLines : forwardLines;
                for (const auto *lm : list) {
                    const auto *st = dynamic_cast<const LineStandard *>(resolveStandard(*lm));
                    if (!st) continue;
                    if (freq < st->minFrequency() || freq > st->maxFrequency()) continue;
                    double idealFreq = (st->minFrequency() + st->maxFrequency()) * 0.5;
                    double mismatch = idealFreq / freq;
                    if (mismatch < 1.0) mismatch = 1.0 / mismatch;
                    if (mismatch < closestRatio) {
                        closestRatio = mismatch;
                        closestReversed = (dir > 0);
                        closestLine = lm;
                        closestStandard = st;
                    }
                }
            }
            if (!closestLine || !closestStandard) {
                throw std::runtime_error("No Line standard covers frequency " + std::to_string(freq));
            }
            Sparam Sline = closestLine->getMeasuredTwoPort(freq);
            if (closestReversed) {
                Sline.swapPorts(1, 2);
            }

            // UIUC ECE 451 new_TRL.pdf pp. 17-29
            auto R_T = Tparam(Sthrough);
            auto R_D = Tparam(Sline);
            auto T = R_D * R_T.inverse();
            Complex a_over_c, b;
            util::solveQuadratic(T.get(2, 1), T.get(2, 2) - T.get(1, 1), -T.get(1, 2), b, a_over_c);
            if (std::abs(b) >= std::abs(a_over_c)) {
                std::swap(b, a_over_c);
            }
            auto g = R_T.get(2, 2);
            auto d = R_T.get(1, 1) / g;
            auto e = R_T.get(1, 2) / g;
            auto fval = R_T.get(2, 1) / g;

            auto r22_rho22 = g * (1.0 - e / a_over_c) / (1.0 - b / a_over_c);
            auto gamma = (fval - d / a_over_c) / (1.0 - e / a_over_c);
            auto beta_over_alpha = (e - b) / (d - b * fval);
            auto alpha_a = (d - b * fval) / (1.0 - e / a_over_c);
            auto w1 = r1->getMeasuredOnePort(freq);
            auto w2 = r2->getMeasuredOnePort(freq);
            auto a = std::sqrt((w1 - b) / (w2 + gamma) * (1.0 + w2 * beta_over_alpha) / (1.0 - w1 / a_over_c) * alpha_a);
            auto reflection = (w1 - b) / (a * (1.0 - w1 / a_over_c));
            if ((reflection.real() > 0.0 && reflectionIsNegative) || (reflection.real() < 0.0 && !reflectionIsNegative)) {
                a = -a;
            }

            Complex r22(1.0, 0.0);
            auto rho22 = r22_rho22 / r22;
            auto alpha = alpha_a / a;
            auto beta = beta_over_alpha * alpha;
            auto c = a / a_over_c;
            auto Box_A = Tparam(r22 * a, r22 * b, r22 * c, r22);
            auto Box_B = Tparam(rho22 * alpha, rho22 * beta, rho22 * gamma, rho22);
            auto S_A = Sparam(Box_A);
            point.D[i] = S_A.get(1, 1);
            point.R[i] = S_A.get(1, 2);
            point.S[i] = S_A.get(2, 2);
            auto S_B = Sparam(Box_B);
            point.L[i][j] = S_B.get(1, 1);
            point.T[i][j] = S_B.get(2, 1);
            point.I[i][j] = {0.0, 0.0};
        }
    }
    return point;
}

void Calibration::computeSOLRAll(const std::vector<double> &freqs) {
    // Ferrero & Pisani (1992) Unknown Through (SOLR) 8-term reciprocal calibration.
    const size_t N = freqs.size();
    const size_t nports = m_ports.size();
    std::vector<ErrorTermsPoint> pts;
    pts.reserve(N);
    std::vector<SolvedThrough> solved_list;

    const auto *iso = findMeasurement(MeasType::Isolation);
    for (size_t k = 0; k < N; k++) {
        auto pt = computeOSL(freqs[k]);
        if (iso) {
            for (size_t i = 0; i < nports; i++) {
                for (size_t j = 0; j < nports; j++) {
                    if (i != j) {
                        pt.I[i][j] = iso->getMeasuredIsolation(freqs[k], m_ports[j], m_ports[i]);
                    }
                }
            }
        }
        pts.push_back(std::move(pt));
    }

    for (size_t i = 0; i < nports; i++) {
        for (size_t j = i + 1; j < nports; j++) {
            unsigned int p1 = m_ports[i];
            unsigned int p2 = m_ports[j];
            const auto *tf = findMeasurement(MeasType::Through, p1, p2);
            const auto *tr = findMeasurement(MeasType::Through, p2, p1);
            if (!tf && !tr) {
                throw std::runtime_error("Missing Through measurement between ports "
                                         + std::to_string(p1) + " and " + std::to_string(p2));
            }

            std::vector<Eigen::Matrix2cd> M_list(N);
            std::vector<Complex> T12_cand(N);
            std::vector<Complex> s21_sq(N);

            for (size_t k = 0; k < N; k++) {
                double f = freqs[k];
                Sparam Sm(2);
                if (tf) {
                    Sm = tf->getMeasuredTwoPort(f);
                } else {
                    Sm = tr->getMeasuredTwoPort(f);
                    Sm.swapPorts(1, 2);
                }
                const auto &pt = pts[k];
                Complex s11m = Sm.get(1, 1);
                Complex s21m = Sm.get(2, 1) - pt.I[i][j];
                Complex s12m = Sm.get(1, 2) - pt.I[j][i];
                Complex s22m = Sm.get(2, 2);
                if (std::abs(s21m) < 1e-12 || std::abs(s12m) < 1e-12) {
                    throw std::runtime_error("Unknown Through measurement has near-zero transmission at "
                                             + std::to_string(f) + " Hz");
                }
                Sparam Sm_corr(s11m, s12m, s21m, s22m);
                Tparam TM(Sm_corr);

                Complex D1 = pt.D[i], S1 = pt.S[i], R1 = pt.R[i];
                Complex D2 = pt.D[j], S2 = pt.S[j], R2 = pt.R[j];
                if (std::abs(R1) < 1e-15 || std::abs(R2) < 1e-15) {
                    throw std::runtime_error("Degenerate 1-port OSL tracking term in SOLR");
                }

                Eigen::Matrix2cd TA_t, TB_t;
                TA_t << (R1 - D1 * S1), D1,
                        -S1,            Complex(1.0, 0.0);
                TB_t << (R2 - D2 * S2), S2,
                        -D2,            Complex(1.0, 0.0);

                // T_M = (1 / T12) * TA_t * T_thru * TB_t  =>  T_thru = T12 * (TA_t^-1 * T_M * TB_t^-1)
                Eigen::Matrix2cd M = TA_t.inverse() * TM.data * TB_t.inverse();
                Complex T12_sq = R1 * R2 * (s21m / s12m);
                Complex t12 = std::sqrt(T12_sq);
                M_list[k] = M;
                T12_cand[k] = t12;
                // S21_thru^2 = 1 / (T12^2 * M(1,1)^2) is strictly sign-independent
                s21_sq[k] = Complex(1.0, 0.0) / (T12_sq * M(1, 1) * M(1, 1));
            }

            // Estimate group delay from unwrapped phase slope of S21_thru(f)^2 = |S21|^2 * exp(-j 4 pi f tau)
            double tau_est_s = 0.0;
            if (N >= 2) {
                std::vector<double> ph2(N);
                ph2[0] = std::arg(s21_sq[0]);
                for (size_t k = 1; k < N; k++) {
                    double d = std::arg(s21_sq[k]) - std::arg(s21_sq[k - 1]);
                    while (d > M_PI) d -= 2.0 * M_PI;
                    while (d < -M_PI) d += 2.0 * M_PI;
                    ph2[k] = ph2[k - 1] + d;
                }
                double mean_f = 0.0, mean_p = 0.0;
                for (size_t k = 0; k < N; k++) {
                    mean_f += freqs[k];
                    mean_p += ph2[k];
                }
                mean_f /= static_cast<double>(N);
                mean_p /= static_cast<double>(N);
                double num = 0.0, den = 0.0;
                for (size_t k = 0; k < N; k++) {
                    double df = freqs[k] - mean_f;
                    num += df * (ph2[k] - mean_p);
                    den += df * df;
                }
                if (den > 0.0) {
                    tau_est_s = std::max(0.0, -(num / den) / (4.0 * M_PI));
                }
            }
            double tau_ref_s = (std::abs(m_solrDelayHintPs) > 0.0) ? (m_solrDelayHintPs * 1e-12) : tau_est_s;

            // Continuously unwrap the +-1 square-root branch across frequency using tau_ref_s
            std::vector<Complex> s21_thru(N);
            for (size_t k = 0; k < N; k++) {
                Complex t12 = T12_cand[k];
                const auto &M = M_list[k];
                Complex s21_c = Complex(1.0, 0.0) / (t12 * M(1, 1));
                Complex ref = (k == 0)
                    ? std::polar(1.0, -2.0 * M_PI * freqs[0] * tau_ref_s)
                    : s21_thru[k - 1] * std::polar(1.0, -2.0 * M_PI * (freqs[k] - freqs[k - 1]) * tau_ref_s);
                if (std::real(s21_c * std::conj(ref)) < 0.0) {
                    t12 = -t12;
                    s21_c = -s21_c;
                }
                T12_cand[k] = t12;
                s21_thru[k] = s21_c;
            }

            // Global sign alignment against causal reference exp(-j 2 pi f tau_ref_s) (plus optional user flip)
            Complex proj(0.0, 0.0);
            for (size_t k = 0; k < N; k++) {
                proj += s21_thru[k] * std::polar(1.0, 2.0 * M_PI * freqs[k] * tau_ref_s);
            }
            bool invert_global = (proj.real() < 0.0);
            if (m_solrFlipPhase) {
                invert_global = !invert_global;
            }
            if (invert_global) {
                for (size_t k = 0; k < N; k++) {
                    T12_cand[k] = -T12_cand[k];
                    s21_thru[k] = -s21_thru[k];
                }
            }

            SolvedThrough solved;
            solved.port1 = p1;
            solved.port2 = p2;
            solved.standard_id = util::randomU64();
            while (solved.standard_id == 0 || m_calkit.findById(solved.standard_id) != nullptr) {
                solved.standard_id = util::randomU64();
            }
            solved.estimated_delay_ps = tau_est_s * 1e12;
            solved.used_delay_ps = tau_ref_s * 1e12;
            solved.touchstone = Touchstone(2);
            solved.touchstone.setFilename("SOLR/UnknownThrough_P" + std::to_string(p1) + "P" + std::to_string(p2));
            double min_db = std::numeric_limits<double>::max();
            double max_db = -std::numeric_limits<double>::max();

            for (size_t k = 0; k < N; k++) {
                auto &pt = pts[k];
                Complex t12 = T12_cand[k];
                Complex t21 = (pt.R[i] * pt.R[j]) / t12;
                pt.L[i][j] = pt.S[j];
                pt.L[j][i] = pt.S[i];
                pt.T[i][j] = t12;
                pt.T[j][i] = t21;

                Tparam Tt(2);
                Tt.data = t12 * M_list[k];
                Sparam St(Tt);
                Complex s_fwd = 0.5 * (St.get(1, 2) + St.get(2, 1));
                St.set(1, 2, s_fwd);
                St.set(2, 1, s_fwd);
                double mag_db = 20.0 * std::log10(std::max(std::abs(s_fwd), 1e-12));
                if (mag_db < min_db) min_db = mag_db;
                if (mag_db > max_db) max_db = mag_db;

                Touchstone::Datapoint dp;
                dp.frequency = freqs[k];
                dp.S = {St.get(1, 1), St.get(1, 2), St.get(2, 1), St.get(2, 2)};
                solved.touchstone.addDatapoint(std::move(dp));
            }
            solved.s21_min_db = (N > 0) ? min_db : 0.0;
            solved.s21_max_db = (N > 0) ? max_db : 0.0;
            solved_list.push_back(std::move(solved));
        }
    }

    m_points = std::move(pts);
    m_solrThroughs = std::move(solved_list);
}

void Calibration::compute(CalType type, const std::vector<unsigned int> &ports) {
    if (type == CalType::None) {
        clearComputed();
        return;
    }
    auto grid = determineGrid(type, ports);

    m_type = type;
    m_ports = ports;
    m_isLog = grid.is_log;
    m_points.clear();
    m_solrThroughs.clear();
    m_points.reserve(grid.num_points);

    double logStart = grid.is_log ? std::log10(grid.f_start) : 0.0;
    double logStop = grid.is_log ? std::log10(grid.f_stop) : 0.0;

    std::vector<double> freqs;
    freqs.reserve(grid.num_points);
    for (size_t idx = 0; idx < grid.num_points; idx++) {
        double f = grid.f_start;
        if (grid.num_points > 1) {
            double frac = static_cast<double>(idx) / static_cast<double>(grid.num_points - 1);
            if (grid.is_log) {
                f = std::pow(10.0, logStart + (logStop - logStart) * frac);
            } else {
                f = grid.f_start + (grid.f_stop - grid.f_start) * frac;
            }
            // Snap endpoints exactly so float rounding never misses exact boundary comparison
            if (idx == 0) f = grid.f_start;
            if (idx == grid.num_points - 1) f = grid.f_stop;
        }
        freqs.push_back(f);
    }

    if (type == CalType::SOLR) {
        computeSOLRAll(freqs);
        return;
    }

    for (double f : freqs) {
        switch (type) {
            case CalType::OSL:
                m_points.push_back(computeOSL(f));
                break;
            case CalType::SOLT:
                m_points.push_back(computeSOLT(f));
                break;
            case CalType::SOLTwithoutRxMatch:
                m_points.push_back(computeSOLTwithoutRxMatch(f));
                break;
            case CalType::ThroughNormalization:
                m_points.push_back(computeThroughNormalization(f));
                break;
            case CalType::TRL:
                m_points.push_back(computeTRL(f));
                break;
            case CalType::SOLR:
            case CalType::None:
                break;
        }
    }
}

ErrorTermsPoint Calibration::getPointAt(double frequency) const {
    if (frequency <= m_points.front().frequency) {
        return m_points.front();
    }
    if (frequency >= m_points.back().frequency) {
        return m_points.back();
    }
    auto lower = std::lower_bound(m_points.begin(), m_points.end(), frequency,
                                  [](const ErrorTermsPoint &lhs, double rhs) { return lhs.frequency < rhs; });
    if (lower == m_points.begin()) return m_points.front();
    if (lower == m_points.end()) return m_points.back();
    const auto &highPoint = *lower;
    const auto &lowPoint = *std::prev(lower);
    double denom = highPoint.frequency - lowPoint.frequency;
    double alpha = denom == 0.0 ? 0.0 : (frequency - lowPoint.frequency) / denom;
    return lowPoint.interpolate(highPoint, alpha);
}

InterpolationType Calibration::getInterpolation(const double *frequencies, size_t count) const {
    if (!isActive() || count == 0) {
        return InterpolationType::NoCalibration;
    }
    double f_start = frequencies[0];
    double f_stop = frequencies[count - 1];
    if (f_start < m_points.front().frequency - 1e-3 || f_stop > m_points.back().frequency + 1e-3) {
        return InterpolationType::Extrapolate;
    }
    bool all_exact = true;
    for (size_t k = 0; k < count; k++) {
        double f = frequencies[k];
        auto it = std::lower_bound(m_points.begin(), m_points.end(), f,
                                   [](const ErrorTermsPoint &lhs, double rhs) { return lhs.frequency < rhs; });
        double best = std::numeric_limits<double>::max();
        if (it != m_points.end()) best = std::min(best, std::abs(it->frequency - f));
        if (it != m_points.begin()) best = std::min(best, std::abs(std::prev(it)->frequency - f));
        if (best > 100.0) {
            all_exact = false;
            break;
        }
    }
    if (!all_exact) {
        return InterpolationType::Interpolate;
    }
    if (count == m_points.size()
        && std::abs(f_start - m_points.front().frequency) <= 100.0
        && std::abs(f_stop - m_points.back().frequency) <= 100.0) {
        return InterpolationType::Unchanged;
    }
    return InterpolationType::Exact;
}

void Calibration::correctPoint(double frequency, std::map<std::string, std::complex<double>> &s_map) const {
    if (!isActive() || !std::isfinite(frequency)) return;
    size_t n = m_ports.size();
    ErrorTermsPoint p = getPointAt(frequency);

    Eigen::MatrixXcd S(n, n);
    Eigen::MatrixXcd a(n, n);
    Eigen::MatrixXcd b(n, n);

    for (size_t i = 0; i < n; i++) {
        for (size_t j = 0; j < n; j++) {
            std::string name = "S" + std::to_string(m_ports[j]) + std::to_string(m_ports[i]);
            auto it = s_map.find(name);
            if (it == s_map.end()) {
                S(j, i) = {0.0, 0.0};
            } else {
                S(j, i) = it->second;
                if (j != i) {
                    S(j, i) -= p.I[i][j];
                }
            }
        }
    }

    for (size_t i = 0; i < n; i++) {
        for (size_t j = 0; j < n; j++) {
            if (i == j) {
                a(j, i) = 1.0 + (p.S[i] / p.R[i]) * (S(j, i) - p.D[i]);
                b(j, i) = (1.0 / p.R[i]) * (S(j, i) - p.D[i]);
            } else {
                a(j, i) = p.L[i][j] * S(j, i) / p.T[i][j];
                b(j, i) = S(j, i) / p.T[i][j];
            }
        }
    }
    S = b * a.inverse();

    for (size_t i = 0; i < n; i++) {
        for (size_t j = 0; j < n; j++) {
            std::string name = "S" + std::to_string(m_ports[j]) + std::to_string(m_ports[i]);
            s_map[name] = S(j, i);
        }
    }
}

void Calibration::correctSweep2Port(const double *frequencies,
                                    std::complex<double> *s11,
                                    std::complex<double> *s21,
                                    std::complex<double> *s12,
                                    std::complex<double> *s22,
                                    size_t count) const {
    if (!isActive() || count == 0) return;

    // Fast path for standard 1-port ({1} or {2}) and 2-port ({1, 2}) calibrations
    if (m_ports.size() == 1 && (m_ports[0] == 1 || m_ports[0] == 2)) {
        std::complex<double> *target = (m_ports[0] == 1) ? s11 : s22;
        if (!target) return;
        for (size_t k = 0; k < count; k++) {
            if (!std::isfinite(frequencies[k])) continue;
            ErrorTermsPoint p = getPointAt(frequencies[k]);
            auto diff = target[k] - p.D[0];
            auto a00 = 1.0 + (p.S[0] / p.R[0]) * diff;
            auto b00 = diff / p.R[0];
            target[k] = b00 / a00;
        }
        return;
    }

    if (m_ports.size() == 2 && m_ports[0] == 1 && m_ports[1] == 2) {
        for (size_t k = 0; k < count; k++) {
            if (!std::isfinite(frequencies[k])) continue;
            ErrorTermsPoint p = getPointAt(frequencies[k]);
            Eigen::Matrix2cd S, a, b;
            S(0, 0) = s11 ? s11[k] : Complex(0.0, 0.0);
            S(1, 0) = s21 ? (s21[k] - p.I[0][1]) : Complex(0.0, 0.0);
            S(0, 1) = s12 ? (s12[k] - p.I[1][0]) : Complex(0.0, 0.0);
            S(1, 1) = s22 ? s22[k] : Complex(0.0, 0.0);

            a(0, 0) = 1.0 + (p.S[0] / p.R[0]) * (S(0, 0) - p.D[0]);
            b(0, 0) = (S(0, 0) - p.D[0]) / p.R[0];
            a(1, 1) = 1.0 + (p.S[1] / p.R[1]) * (S(1, 1) - p.D[1]);
            b(1, 1) = (S(1, 1) - p.D[1]) / p.R[1];

            a(1, 0) = p.L[0][1] * S(1, 0) / p.T[0][1];
            b(1, 0) = S(1, 0) / p.T[0][1];
            a(0, 1) = p.L[1][0] * S(0, 1) / p.T[1][0];
            b(0, 1) = S(0, 1) / p.T[1][0];

            Eigen::Matrix2cd corr = b * a.inverse();
            if (s11) s11[k] = corr(0, 0);
            if (s21) s21[k] = corr(1, 0);
            if (s12) s12[k] = corr(0, 1);
            if (s22) s22[k] = corr(1, 1);
        }
        return;
    }

    // Fallback to general N-port path (e.g., ports=[2, 1])
    for (size_t k = 0; k < count; k++) {
        std::map<std::string, Complex> s_map;
        if (s11) s_map["S11"] = s11[k];
        if (s21) s_map["S21"] = s21[k];
        if (s12) s_map["S12"] = s12[k];
        if (s22) s_map["S22"] = s22[k];
        correctPoint(frequencies[k], s_map);
        if (s11 && s_map.count("S11")) s11[k] = s_map["S11"];
        if (s21 && s_map.count("S21")) s21[k] = s_map["S21"];
        if (s12 && s_map.count("S12")) s12[k] = s_map["S12"];
        if (s22 && s_map.count("S22")) s22[k] = s_map["S22"];
    }
}

nlohmann::json Calibration::toJSON() const {
    nlohmann::json j;
    j["format"] = 3;
    // For SOLR (Unknown Through), export standard format-3 "SOLT" with the solved reciprocal
    // Through embedded as a Touchstone standard so official LibreVNA-GUI loads it natively
    // with mathematically identical error terms.
    bool export_solr_as_solt = (m_type == CalType::SOLR && !m_solrThroughs.empty());
    j["type"] = export_solr_as_solt ? std::string("SOLT") : calTypeToString(m_type);
    j["ports"] = m_ports;
    j["device"] = m_deviceSerial;
    j["version"] = m_version;

    nlohmann::json calkit_json = m_calkit.toJSON();
    if (export_solr_as_solt) {
        if (!calkit_json.contains("standards") || !calkit_json["standards"].is_array()) {
            calkit_json["standards"] = nlohmann::json::array();
        }
        for (const auto &st : m_solrThroughs) {
            ThroughStandard synth(
                "SOLR Unknown Through P" + std::to_string(st.port1) + "-P" + std::to_string(st.port2),
                50.0, 0.0, 0.0, st.standard_id);
            synth.setTouchstone(st.touchstone);
            calkit_json["standards"].push_back({
                {"type", "Through"},
                {"params", synth.toJSON()},
            });
        }
    }
    j["calkit"] = std::move(calkit_json);

    nlohmann::json meas = nlohmann::json::array();
    for (const auto &m : m_measurements) {
        auto mj = m.toJSON();
        if (export_solr_as_solt && m.type == MeasType::Through) {
            for (const auto &st : m_solrThroughs) {
                if (m.port1 == st.port1 && m.port2 == st.port2) {
                    mj["data"]["standard"] = st.standard_id;
                    mj["data"]["reverseStandard"] = false;
                    break;
                }
                if (m.port1 == st.port2 && m.port2 == st.port1) {
                    mj["data"]["standard"] = st.standard_id;
                    mj["data"]["reverseStandard"] = true;
                    break;
                }
            }
        }
        meas.push_back(std::move(mj));
    }
    j["measurements"] = std::move(meas);
    return j;
}

void Calibration::fromJSON(const nlohmann::json &j) {
    unsigned int format = j.value("format", 0U);
    if (format == 0) {
        if (j.contains("port1StandardMale")) {
            format = 2;
        } else if (j.contains("version")) {
            format = 3;
        }
    }
    if (format != 3) {
        throw std::runtime_error("Only LibreVNA format 3 calibration files are supported (got format "
                                 + std::to_string(format) + ")");
    }
    clearMeasurements();

    if (j.contains("calkit") && j["calkit"].is_object()) {
        m_calkit.fromJSON(j["calkit"]);
    } else {
        m_calkit = Calkit::makeDefault();
    }
    m_deviceSerial = j.value("device", std::string(""));
    if (j.contains("version") && j["version"].is_string()) {
        m_version = j["version"].get<std::string>();
    }
    if (j.contains("measurements") && j["measurements"].is_array()) {
        for (const auto &entry : j["measurements"]) {
            m_measurements.push_back(CalMeasurement::fromJSON(entry));
        }
    }
    CalType ct = calTypeFromString(j.value("type", std::string("None")));
    std::vector<unsigned int> ports;
    if (j.contains("ports") && j["ports"].is_array()) {
        ports = j["ports"].get<std::vector<unsigned int>>();
    }
    if (ct != CalType::None) {
        compute(ct, ports);
    }
}

nlohmann::json Calibration::infoJSON() const {
    nlohmann::json j;
    j["active"] = isActive();
    j["type"] = calTypeToString(m_type);
    j["ports"] = m_ports;
    j["device"] = m_deviceSerial;
    j["version"] = m_version;
    j["points"] = m_points.size();
    j["is_log"] = m_isLog;
    if (!m_points.empty()) {
        j["start_hz"] = m_points.front().frequency;
        j["stop_hz"] = m_points.back().frequency;
    } else {
        j["start_hz"] = nullptr;
        j["stop_hz"] = nullptr;
    }
    j["calkit"] = {
        {"manufacturer", m_calkit.manufacturer},
        {"serialnumber", m_calkit.serialnumber},
        {"description", m_calkit.description},
        {"standards_count", m_calkit.standards().size()},
    };
    nlohmann::json meas = nlohmann::json::array();
    for (const auto &m : m_measurements) {
        nlohmann::json entry = {
            {"type", measTypeToString(m.type)},
            {"points", m.numPoints()},
            {"start_hz", m.minFreq()},
            {"stop_hz", m.maxFreq()},
            {"timestamp", m.timestamp},
            {"standard_id", m.standard_id},
        };
        if (m.isOnePort()) {
            entry["port"] = m.port;
        } else if (m.isTwoPort()) {
            entry["port1"] = m.port1;
            entry["port2"] = m.port2;
            entry["reverse_standard"] = m.reverseStandard;
        }
        meas.push_back(std::move(entry));
    }
    j["measurements"] = std::move(meas);
    if (m_type == CalType::SOLR && !m_solrThroughs.empty()) {
        nlohmann::json solr_arr = nlohmann::json::array();
        for (const auto &st : m_solrThroughs) {
            solr_arr.push_back({
                {"port1", st.port1},
                {"port2", st.port2},
                {"estimated_delay_ps", st.estimated_delay_ps},
                {"used_delay_ps", st.used_delay_ps},
                {"s21_min_db", st.s21_min_db},
                {"s21_max_db", st.s21_max_db},
            });
        }
        j["solr"] = {
            {"delay_hint_ps", m_solrDelayHintPs},
            {"flip_phase", m_solrFlipPhase},
            {"throughs", std::move(solr_arr)},
        };
    }
    return j;
}

nlohmann::json Calibration::errorTermsJSON() const {
    auto pair = [](const Complex &c) { return nlohmann::json::array({c.real(), c.imag()}); };
    nlohmann::json j;
    j["type"] = calTypeToString(m_type);
    j["ports"] = m_ports;
    nlohmann::json pts = nlohmann::json::array();
    for (const auto &p : m_points) {
        nlohmann::json jp;
        jp["frequency"] = p.frequency;
        size_t n = m_ports.size();
        nlohmann::json jD = nlohmann::json::array(), jR = nlohmann::json::array(), jS = nlohmann::json::array();
        nlohmann::json jL = nlohmann::json::array(), jT = nlohmann::json::array(), jI = nlohmann::json::array();
        for (size_t i = 0; i < n; i++) {
            jD.push_back(pair(p.D[i]));
            jR.push_back(pair(p.R[i]));
            jS.push_back(pair(p.S[i]));
            nlohmann::json rL = nlohmann::json::array(), rT = nlohmann::json::array(), rI = nlohmann::json::array();
            for (size_t k = 0; k < n; k++) {
                rL.push_back(pair(p.L[i][k]));
                rT.push_back(pair(p.T[i][k]));
                rI.push_back(pair(p.I[i][k]));
            }
            jL.push_back(std::move(rL));
            jT.push_back(std::move(rT));
            jI.push_back(std::move(rI));
        }
        jp["D"] = std::move(jD);
        jp["R"] = std::move(jR);
        jp["S"] = std::move(jS);
        jp["L"] = std::move(jL);
        jp["T"] = std::move(jT);
        jp["I"] = std::move(jI);
        pts.push_back(std::move(jp));
    }
    j["points"] = std::move(pts);
    return j;
}

}  // namespace librevna_math
