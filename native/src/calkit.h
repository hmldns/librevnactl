// Extracted and adapted from jankae/LibreVNA (GPL-3.0)
// Original: Software/PC_Application/LibreVNA-GUI/Calibration/calstandard.h & calkit.h
#pragma once

#include <complex>
#include <cstdint>
#include <limits>
#include <memory>
#include <optional>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "parameters.h"
#include "touchstone.h"

namespace librevna_math {

enum class StandardType {
    Open,
    Short,
    Load,
    Reflect,
    Through,
    Line,
};

std::string standardTypeToString(StandardType type);
StandardType standardTypeFromString(const std::string &name);

class CalStandard {
public:
    CalStandard(StandardType type, std::string name = "", uint64_t id = 0);
    virtual ~CalStandard() = default;

    StandardType type() const { return m_type; }
    const std::string &name() const { return m_name; }
    void setName(std::string n) { m_name = std::move(n); }
    uint64_t id() const { return m_id; }
    void setId(uint64_t v) { m_id = v; }

    virtual double minFrequency() const;
    virtual double maxFrequency() const;
    virtual std::complex<double> toS11(double freq) const;
    virtual Sparam toSparam(double freq) const;

    virtual nlohmann::json toJSON() const;
    virtual void fromJSON(const nlohmann::json &j);

    void setTouchstone(const Touchstone &ts) { m_touchstone = ts; }
    void clearTouchstone() { m_touchstone.reset(); }
    const std::optional<Touchstone> &touchstone() const { return m_touchstone; }

    static std::unique_ptr<CalStandard> createFromJSON(const nlohmann::json &entry);

protected:
    StandardType m_type;
    std::string m_name;
    uint64_t m_id = 0;
    std::optional<Touchstone> m_touchstone;
};

class OpenStandard : public CalStandard {
public:
    explicit OpenStandard(std::string name = "Ideal Open Standard",
                          double z0 = 50.0, double delay_ps = 0.0, double loss_Gohm_s = 0.0,
                          double c0 = 0.0, double c1 = 0.0, double c2 = 0.0, double c3 = 0.0,
                          uint64_t id = 0);

    double Z0 = 50.0;
    double delay = 0.0;  // picoseconds (ps)
    double loss = 0.0;   // GOhm/s
    double C0 = 0.0;     // 1e-15 F
    double C1 = 0.0;     // 1e-27 F/Hz
    double C2 = 0.0;     // 1e-36 F/Hz^2
    double C3 = 0.0;     // 1e-45 F/Hz^3

    std::complex<double> toS11(double freq) const override;
    nlohmann::json toJSON() const override;
    void fromJSON(const nlohmann::json &j) override;
};

class ShortStandard : public CalStandard {
public:
    explicit ShortStandard(std::string name = "Ideal Short Standard",
                           double z0 = 50.0, double delay_ps = 0.0, double loss_Gohm_s = 0.0,
                           double l0 = 0.0, double l1 = 0.0, double l2 = 0.0, double l3 = 0.0,
                           uint64_t id = 0);

    double Z0 = 50.0;
    double delay = 0.0;  // picoseconds (ps)
    double loss = 0.0;   // GOhm/s
    double L0 = 0.0;     // 1e-12 H
    double L1 = 0.0;     // 1e-24 H/Hz
    double L2 = 0.0;     // 1e-33 H/Hz^2
    double L3 = 0.0;     // 1e-42 H/Hz^3

    std::complex<double> toS11(double freq) const override;
    nlohmann::json toJSON() const override;
    void fromJSON(const nlohmann::json &j) override;
};

class LoadStandard : public CalStandard {
public:
    explicit LoadStandard(std::string name = "Ideal Load Standard",
                          double z0 = 50.0, double delay_ps = 0.0, double loss_Gohm_s = 0.0,
                          double resistance = 50.0, double c_parallel_F = 0.0,
                          double l_series_H = 0.0, bool c_first = true,
                          uint64_t id = 0);

    double Z0 = 50.0;
    double delay = 0.0;        // picoseconds (ps)
    double loss = 0.0;         // GOhm/s
    double resistance = 50.0;  // Ohms
    double Cparallel = 0.0;    // Farads (SI)
    double Lseries = 0.0;      // Henrys (SI)
    bool Cfirst = true;

    std::complex<double> toS11(double freq) const override;
    nlohmann::json toJSON() const override;
    void fromJSON(const nlohmann::json &j) override;
};

class ReflectStandard : public CalStandard {
public:
    explicit ReflectStandard(std::string name = "Reflect Standard", bool is_short = true, uint64_t id = 0);

    bool isShort = true;

    nlohmann::json toJSON() const override;
    void fromJSON(const nlohmann::json &j) override;
};

class ThroughStandard : public CalStandard {
public:
    explicit ThroughStandard(std::string name = "Ideal Through Standard",
                             double z0 = 50.0, double delay_ps = 0.0, double loss_Gohm_s = 0.0,
                             uint64_t id = 0);

    double Z0 = 50.0;
    double delay = 0.0;  // picoseconds (ps)
    double loss = 0.0;   // GOhm/s

    Sparam toSparam(double freq) const override;
    nlohmann::json toJSON() const override;
    void fromJSON(const nlohmann::json &j) override;
};

class LineStandard : public CalStandard {
public:
    explicit LineStandard(std::string name = "Line Standard", double delay_s = 0.0, double z0 = 50.0, uint64_t id = 0);

    double Z0 = 50.0;
    double delay = 0.0;  // seconds (s) — matches LibreVNA format 3

    double minFrequency() const override;
    double maxFrequency() const override;
    nlohmann::json toJSON() const override;
    void fromJSON(const nlohmann::json &j) override;
};

class Calkit {
public:
    Calkit();

    std::string manufacturer;
    std::string serialnumber;
    std::string description;
    std::string version = "1.6.5-librevnactl";

    static Calkit makeDefault();

    void clear();
    void addStandard(std::unique_ptr<CalStandard> standard);
    const CalStandard *findById(uint64_t id) const;
    const CalStandard *findFirstByType(StandardType type) const;
    const std::vector<std::unique_ptr<CalStandard>> &standards() const { return m_standards; }

    nlohmann::json toJSON() const;
    void fromJSON(const nlohmann::json &j);

private:
    std::vector<std::unique_ptr<CalStandard>> m_standards;
};

}  // namespace librevna_math
