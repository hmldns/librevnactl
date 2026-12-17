// Extracted and adapted from jankae/LibreVNA (GPL-3.0)
// Original: Software/PC_Application/LibreVNA-GUI/touchstone.cpp
#include "touchstone.h"
#include "util.h"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <fstream>
#include <sstream>
#include <stdexcept>

namespace librevna_math {

void Touchstone::addDatapoint(Datapoint d) {
    if (d.S.size() != m_ports * m_ports) {
        throw std::runtime_error("Touchstone datapoint S-parameter count does not match ports^2");
    }
    if (m_datapoints.empty() || d.frequency >= m_datapoints.back().frequency) {
        m_datapoints.push_back(std::move(d));
    } else {
        auto it = std::lower_bound(m_datapoints.begin(), m_datapoints.end(), d.frequency,
                                   [](const Datapoint &lhs, double rhs) { return lhs.frequency < rhs; });
        m_datapoints.insert(it, std::move(d));
    }
}

double Touchstone::minFreq() const {
    return m_datapoints.empty() ? 0.0 : m_datapoints.front().frequency;
}

double Touchstone::maxFreq() const {
    return m_datapoints.empty() ? 0.0 : m_datapoints.back().frequency;
}

Touchstone::Datapoint Touchstone::interpolate(double frequency) const {
    Datapoint ret;
    ret.frequency = frequency;
    ret.S.assign(m_ports * m_ports, std::complex<double>(0.0, 0.0));
    if (m_datapoints.empty()) {
        return ret;
    }
    if (frequency <= m_datapoints.front().frequency) {
        ret.S = m_datapoints.front().S;
        return ret;
    }
    if (frequency >= m_datapoints.back().frequency) {
        ret.S = m_datapoints.back().S;
        return ret;
    }
    auto high = std::lower_bound(m_datapoints.begin(), m_datapoints.end(), frequency,
                                 [](const Datapoint &lhs, double rhs) { return lhs.frequency < rhs; });
    auto low = std::prev(high);
    double denom = high->frequency - low->frequency;
    double alpha = denom == 0.0 ? 0.0 : (frequency - low->frequency) / denom;
    for (size_t i = 0; i < ret.S.size(); i++) {
        ret.S[i] = low->S[i] * (1.0 - alpha) + high->S[i] * alpha;
    }
    return ret;
}

nlohmann::json Touchstone::toJSON() const {
    nlohmann::json j;
    j["ports"] = m_ports;
    j["filename"] = m_filename;
    nlohmann::json pts = nlohmann::json::array();
    for (const auto &d : m_datapoints) {
        nlohmann::json jd;
        jd["frequency"] = d.frequency;
        nlohmann::json sarr = nlohmann::json::array();
        for (const auto &c : d.S) {
            sarr.push_back({{"real", c.real()}, {"imag", c.imag()}});
        }
        jd["Sparams"] = std::move(sarr);
        pts.push_back(std::move(jd));
    }
    j["datapoints"] = std::move(pts);
    return j;
}

void Touchstone::fromJSON(const nlohmann::json &j) {
    m_ports = j.value("ports", 1U);
    m_filename = j.value("filename", std::string(""));
    m_referenceImpedance = 50.0;
    m_datapoints.clear();
    if (j.contains("datapoints") && j["datapoints"].is_array()) {
        for (const auto &jd : j["datapoints"]) {
            Datapoint d;
            d.frequency = jd.value("frequency", 0.0);
            if (jd.contains("Sparams") && jd["Sparams"].is_array()) {
                for (const auto &jc : jd["Sparams"]) {
                    d.S.emplace_back(jc.value("real", 0.0), jc.value("imag", 0.0));
                }
            }
            if (d.S.size() == m_ports * m_ports) {
                addDatapoint(std::move(d));
            }
        }
    }
}

Touchstone Touchstone::fromFile(const std::string &path) {
    unsigned int ports = 0;
    auto dot = path.rfind('.');
    if (dot != std::string::npos && path.size() >= dot + 4) {
        std::string ext = path.substr(dot + 1);
        for (auto &c : ext) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
        if (ext.size() >= 3 && ext.front() == 's' && ext.back() == 'p') {
            ports = static_cast<unsigned int>(std::stoul(ext.substr(1, ext.size() - 2)));
        }
    }
    if (ports == 0) {
        throw std::runtime_error("Cannot determine Touchstone port count from filename: " + path);
    }
    std::ifstream file(path);
    if (!file) {
        throw std::runtime_error("Unable to open Touchstone file: " + path);
    }
    std::ostringstream ss;
    ss << file.rdbuf();
    return fromString(ss.str(), ports, path);
}

Touchstone Touchstone::fromString(const std::string &content, unsigned int ports, const std::string &filename) {
    Touchstone ts(ports);
    ts.m_filename = filename;

    double freq_unit = 1e9;  // Touchstone default: GHz
    std::string fmt = "MA";  // Touchstone default: MA
    std::vector<double> values;

    std::istringstream iss(content);
    std::string line;
    while (std::getline(iss, line)) {
        auto bang = line.find('!');
        if (bang != std::string::npos) line.resize(bang);
        auto first = line.find_first_not_of(" \t\r\n");
        if (first == std::string::npos) continue;
        line = line.substr(first);
        if (line[0] == '#') {
            std::istringstream opt(line.substr(1));
            std::string tok;
            bool next_is_r = false;
            while (opt >> tok) {
                std::string up = tok;
                for (auto &c : up) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
                if (next_is_r) {
                    ts.m_referenceImpedance = std::stod(tok);
                    next_is_r = false;
                } else if (up == "HZ") {
                    freq_unit = 1.0;
                } else if (up == "KHZ") {
                    freq_unit = 1e3;
                } else if (up == "MHZ") {
                    freq_unit = 1e6;
                } else if (up == "GHZ") {
                    freq_unit = 1e9;
                } else if (up == "RI" || up == "MA" || up == "DB") {
                    fmt = up;
                } else if (up == "R") {
                    next_is_r = true;
                }
            }
            continue;
        }
        std::istringstream nums(line);
        double v = 0.0;
        while (nums >> v) {
            values.push_back(v);
        }
    }

    size_t row_len = 1 + 2 * static_cast<size_t>(ports) * ports;
    if (values.empty() || values.size() % row_len != 0) {
        throw std::runtime_error("Invalid Touchstone numeric table length");
    }

    auto make_complex = [&](double a, double b) -> std::complex<double> {
        if (fmt == "RI") return {a, b};
        double mag = (fmt == "DB") ? std::pow(10.0, a / 20.0) : a;
        return std::polar(mag, b * M_PI / 180.0);
    };

    for (size_t offset = 0; offset < values.size(); offset += row_len) {
        Datapoint d;
        d.frequency = values[offset] * freq_unit;
        d.S.reserve(ports * ports);
        for (size_t k = 0; k < static_cast<size_t>(ports) * ports; k++) {
            d.S.push_back(make_complex(values[offset + 1 + 2 * k], values[offset + 2 + 2 * k]));
        }
        // Touchstone 2-port spec writes S11 S21 S12 S22; LibreVNA internal order is row-major [S11, S12, S21, S22]
        if (ports == 2) {
            std::swap(d.S[1], d.S[2]);
        }
        ts.addDatapoint(std::move(d));
    }
    return ts;
}

}  // namespace librevna_math
