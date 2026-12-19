// Extracted and adapted from jankae/LibreVNA (GPL-3.0)
// Original: Software/PC_Application/LibreVNA-GUI/Calibration/calibration.h & calibrationmeasurement.h
#pragma once

#include <complex>
#include <cstdint>
#include <map>
#include <string>
#include <vector>

#include <nlohmann/json.hpp>

#include "calkit.h"
#include "parameters.h"

namespace librevna_math {

enum class CalType {
    None = 0,
    OSL,
    SOLT,
    SOLTwithoutRxMatch,
    ThroughNormalization,
    TRL,
    SOLR,
};

enum class MeasType {
    Open,
    Short,
    Load,
    SlidingLoad,
    Reflect,
    Through,
    Line,
    Isolation,
};

enum class InterpolationType {
    NoCalibration = 0,
    Unchanged = 1,
    Exact = 2,
    Interpolate = 3,
    Extrapolate = 4,
};

std::string calTypeToString(CalType t);
CalType calTypeFromString(const std::string &s);
std::string measTypeToString(MeasType t);
MeasType measTypeFromString(const std::string &s);
std::string interpolationTypeToString(InterpolationType t);

struct OnePortDatapoint {
    double frequency = 0.0;
    std::complex<double> value{0.0, 0.0};

    OnePortDatapoint operator*(double alpha) const {
        return {frequency * alpha, value * alpha};
    }
    OnePortDatapoint operator+(const OnePortDatapoint &rhs) const {
        return {frequency + rhs.frequency, value + rhs.value};
    }
};

struct TwoPortDatapoint {
    double frequency = 0.0;
    Sparam S;

    TwoPortDatapoint() : frequency(0.0), S(2) {}
    TwoPortDatapoint(double f, const Sparam &s) : frequency(f), S(s) {}

    TwoPortDatapoint operator*(double alpha) const {
        return {frequency * alpha, S * alpha};
    }
    TwoPortDatapoint operator+(const TwoPortDatapoint &rhs) const {
        return {frequency + rhs.frequency, S + rhs.S};
    }
};

struct IsolationDatapoint {
    double frequency = 0.0;
    // S[rcv-1][src-1] (0-indexed matrix matching LibreVNA format 3)
    std::vector<std::vector<std::complex<double>>> S;
};

struct CalMeasurement {
    MeasType type = MeasType::Open;
    uint64_t standard_id = 0;  // 0 means none (SlidingLoad / Isolation)
    int64_t timestamp = 0;

    // For OnePort (Open, Short, Load, SlidingLoad, Reflect)
    unsigned int port = 0;  // 1-indexed
    std::vector<OnePortDatapoint> oneport_points;

    // For TwoPort (Through, Line)
    unsigned int port1 = 0;  // 1-indexed
    unsigned int port2 = 0;  // 1-indexed
    bool reverseStandard = false;
    std::vector<TwoPortDatapoint> twoport_points;

    // For Isolation
    std::vector<IsolationDatapoint> isolation_points;

    bool isOnePort() const;
    bool isTwoPort() const;
    size_t numPoints() const;
    double minFreq() const;
    double maxFreq() const;

    std::complex<double> getMeasuredOnePort(double freq) const;
    Sparam getMeasuredTwoPort(double freq) const;
    std::complex<double> getMeasuredIsolation(double freq, unsigned int pRcv, unsigned int pSrc) const;

    nlohmann::json toJSON() const;
    static CalMeasurement fromJSON(const nlohmann::json &entry);
};

struct ErrorTermsPoint {
    double frequency = 0.0;
    std::vector<std::complex<double>> D;  // Directivity [i]
    std::vector<std::complex<double>> R;  // Reflection tracking [i]
    std::vector<std::complex<double>> S;  // Source match [i]
    std::vector<std::vector<std::complex<double>>> L;  // Receiver/load match [src][rcv]
    std::vector<std::vector<std::complex<double>>> T;  // Transmission tracking [src][rcv]
    std::vector<std::vector<std::complex<double>>> I;  // Transmission isolation [src][rcv]

    ErrorTermsPoint interpolate(const ErrorTermsPoint &to, double alpha) const;
};

class Calibration {
public:
    Calibration();

    Calkit &calkit() { return m_calkit; }
    const Calkit &calkit() const { return m_calkit; }
    void setCalkit(Calkit kit) { m_calkit = std::move(kit); }

    const std::string &deviceSerial() const { return m_deviceSerial; }
    void setDeviceSerial(std::string serial) { m_deviceSerial = std::move(serial); }

    const std::string &version() const { return m_version; }
    void setVersion(std::string ver) { m_version = std::move(ver); }

    CalType type() const { return m_type; }
    const std::vector<unsigned int> &ports() const { return m_ports; }
    bool isActive() const { return m_type != CalType::None && !m_points.empty(); }
    bool isLogSweep() const { return m_isLog; }

    const std::vector<CalMeasurement> &measurements() const { return m_measurements; }
    const std::vector<ErrorTermsPoint> &errorTerms() const { return m_points; }

    void clearMeasurements();
    void clearComputed();
    // Replaces existing measurement with same (type, port/port1/port2) unless SlidingLoad or Line (which allow multiple)
    void setMeasurement(CalMeasurement meas);
    void addMeasurement(CalMeasurement meas);

    double minFreq() const { return m_points.empty() ? 0.0 : m_points.front().frequency; }
    double maxFreq() const { return m_points.empty() ? 0.0 : m_points.back().frequency; }

    // Optional Unknown Through (SOLR) solver options: approximate delay hint in ps (0 = auto) and 180° flip
    void setSolrOptions(double delay_hint_ps, bool flip_phase = false) {
        m_solrDelayHintPs = delay_hint_ps;
        m_solrFlipPhase = flip_phase;
    }
    double solrDelayHintPs() const { return m_solrDelayHintPs; }
    bool solrFlipPhase() const { return m_solrFlipPhase; }

    // Computes error terms for given calibration type & 1-indexed ports
    void compute(CalType type, const std::vector<unsigned int> &ports);

    // Interpolation status for a sweep grid
    InterpolationType getInterpolation(const double *frequencies, size_t count) const;

    // Fast 2-port sweep correction (in-place on s11, s21, s12, s22; handles 1-port and 2-port calibrations)
    void correctSweep2Port(const double *frequencies,
                           std::complex<double> *s11,
                           std::complex<double> *s21,
                           std::complex<double> *s12,
                           std::complex<double> *s22,
                           size_t count) const;

    // General single-point correction on map {"S11": ..., "S21": ..., ...}
    void correctPoint(double frequency, std::map<std::string, std::complex<double>> &s_map) const;

    // Format-3 LibreVNA JSON read/write
    nlohmann::json toJSON() const;
    void fromJSON(const nlohmann::json &j);

    // Diagnostic summary JSON (type, ports, freq range, points, measurements present, etc.)
    nlohmann::json infoJSON() const;
    nlohmann::json errorTermsJSON() const;

private:
    const CalMeasurement *findMeasurement(MeasType type, unsigned int p1 = 0, unsigned int p2 = 0) const;
    std::vector<const CalMeasurement *> findMeasurements(MeasType type, unsigned int p1 = 0, unsigned int p2 = 0) const;
    const CalStandard *resolveStandard(const CalMeasurement &m) const;

    struct GridInfo {
        double f_start = 0.0;
        double f_stop = 0.0;
        size_t num_points = 0;
        bool is_log = false;
    };

    struct SolvedThrough {
        unsigned int port1 = 1;
        unsigned int port2 = 2;
        uint64_t standard_id = 0;
        double estimated_delay_ps = 0.0;
        double used_delay_ps = 0.0;
        double s21_min_db = 0.0;
        double s21_max_db = 0.0;
        Touchstone touchstone{2};
    };

    GridInfo determineGrid(CalType type, const std::vector<unsigned int> &ports) const;
    ErrorTermsPoint createInitializedPoint(double f, size_t nports) const;
    ErrorTermsPoint computeOSL(double f) const;
    ErrorTermsPoint computeSOLT(double f) const;
    ErrorTermsPoint computeSOLTwithoutRxMatch(double f) const;
    ErrorTermsPoint computeThroughNormalization(double f) const;
    ErrorTermsPoint computeTRL(double f) const;
    void computeSOLRAll(const std::vector<double> &freqs);
    ErrorTermsPoint getPointAt(double frequency) const;

    Calkit m_calkit;
    std::string m_deviceSerial;
    std::string m_version = "1.6.5-librevnactl";
    CalType m_type = CalType::None;
    std::vector<unsigned int> m_ports;
    bool m_isLog = false;
    double m_solrDelayHintPs = 0.0;
    bool m_solrFlipPhase = false;
    std::vector<SolvedThrough> m_solrThroughs;
    std::vector<CalMeasurement> m_measurements;
    std::vector<ErrorTermsPoint> m_points;
};

}  // namespace librevna_math
