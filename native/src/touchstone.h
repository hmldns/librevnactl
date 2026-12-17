// Extracted and adapted from jankae/LibreVNA (GPL-3.0)
// Original: Software/PC_Application/LibreVNA-GUI/touchstone.h
#pragma once

#include <complex>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

namespace librevna_math {

class Touchstone {
public:
    struct Datapoint {
        double frequency = 0.0;
        // Row-major: 1-port=[S11]; 2-port=[S11, S12, S21, S22] (matches LibreVNA internal JSON layout)
        std::vector<std::complex<double>> S;
    };

    explicit Touchstone(unsigned int ports = 1) : m_ports(ports) {}

    unsigned int ports() const { return m_ports; }
    double referenceImpedance() const { return m_referenceImpedance; }
    void setReferenceImpedance(double z0) { m_referenceImpedance = z0; }
    const std::string &filename() const { return m_filename; }
    void setFilename(const std::string &f) { m_filename = f; }

    size_t datapoints() const { return m_datapoints.size(); }
    const std::vector<Datapoint> &points() const { return m_datapoints; }
    void addDatapoint(Datapoint d);

    double minFreq() const;
    double maxFreq() const;
    Datapoint interpolate(double frequency) const;

    nlohmann::json toJSON() const;
    void fromJSON(const nlohmann::json &j);

    static Touchstone fromFile(const std::string &path);
    static Touchstone fromString(const std::string &content, unsigned int ports, const std::string &filename = "");

private:
    unsigned int m_ports = 1;
    double m_referenceImpedance = 50.0;
    std::string m_filename;
    std::vector<Datapoint> m_datapoints;
};

}  // namespace librevna_math
