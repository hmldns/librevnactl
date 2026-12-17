// Extracted and adapted from jankae/LibreVNA (GPL-3.0)
// Original: Software/PC_Application/LibreVNA-GUI/Util/util.h
#pragma once

#include <algorithm>
#include <cmath>
#include <complex>
#include <cstdint>
#include <functional>
#include <limits>
#include <numeric>
#include <vector>

#ifndef M_PI
#define M_PI 3.14159265358979323846
#endif

namespace librevna_math {
namespace util {

static inline double SparamTodB(double d) {
    return 20.0 * std::log10(d);
}

static inline double SparamTodB(std::complex<double> d) {
    return SparamTodB(std::abs(d));
}

static inline double dBToMagnitude(double dB) {
    return std::pow(10.0, dB / 20.0);
}

static inline double SparamToDegree(std::complex<double> d) {
    return std::arg(d) * 180.0 / M_PI;
}

static inline double SparamToVSWR(double d) {
    double m = std::abs(d);
    if (m < 1.0) {
        return (1.0 + m) / (1.0 - m);
    }
    return std::numeric_limits<double>::quiet_NaN();
}

static inline double SparamToVSWR(std::complex<double> d) {
    return SparamToVSWR(std::abs(d));
}

std::complex<double> SparamToImpedance(std::complex<double> d, std::complex<double> Z0 = 50.0);
std::complex<double> ImpedanceToSparam(std::complex<double> Z, std::complex<double> Z0 = 50.0);

static inline double SparamToResistance(std::complex<double> d, std::complex<double> Z0 = 50.0) {
    return SparamToImpedance(d, Z0).real();
}

static inline double SparamToCapacitance(std::complex<double> d, double freq, std::complex<double> Z0 = 50.0) {
    return -1.0 / (SparamToImpedance(d, Z0).imag() * 2.0 * M_PI * freq);
}

static inline double SparamToInductance(std::complex<double> d, double freq, std::complex<double> Z0 = 50.0) {
    return SparamToImpedance(d, Z0).imag() / (2.0 * M_PI * freq);
}

static inline double SparamToQualityFactor(std::complex<double> d) {
    auto imp = SparamToImpedance(d);
    return std::abs(imp.imag()) / imp.real();
}

template <typename T, typename C>
T interpolate(const std::vector<T> &list, C target, std::function<C(const T &)> extract) {
    T ret{};
    if (!list.empty()) {
        auto it = std::lower_bound(list.begin(), list.end(), target,
                                   [&](const T &lhs, C rhs) -> bool { return extract(lhs) < rhs; });
        if (it == list.begin()) {
            ret = list.front();
        } else if (it == list.end()) {
            ret = list.back();
        } else {
            const auto &highPoint = *it;
            const auto &lowPoint = *std::prev(it);
            double denom = static_cast<double>(extract(highPoint) - extract(lowPoint));
            double alpha = denom == 0.0 ? 0.0 : static_cast<double>(target - extract(lowPoint)) / denom;
            ret = lowPoint * (1.0 - alpha) + highPoint * alpha;
        }
    }
    return ret;
}

std::complex<double> interpolateMagPhase(const std::complex<double> &from,
                                         const std::complex<double> &to,
                                         double alpha);

void unwrapPhase(std::vector<double> &phase, unsigned int start_index = 0);

void linearRegression(const std::vector<double> &input, double &B_0, double &B_1);

uint64_t randomU64(uint64_t max = std::numeric_limits<uint64_t>::max());

std::complex<double> findCenterOfCircle(const std::vector<std::complex<double>> &points);

std::complex<double> addTransmissionLine(std::complex<double> termination_reflection,
                                         double offset_impedance,
                                         double offset_delay,
                                         double offset_loss,
                                         double frequency);

template <typename T>
void solveQuadratic(T a, T b, T c, T &result1, T &result2) {
    T root = std::sqrt(b * b - T(4) * a * c);
    result1 = (-b + root) / (T(2) * a);
    result2 = (-b - root) / (T(2) * a);
}

}  // namespace util
}  // namespace librevna_math
