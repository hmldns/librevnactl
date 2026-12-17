// Extracted and adapted from jankae/LibreVNA (GPL-3.0)
// Original: Software/PC_Application/LibreVNA-GUI/Util/util.cpp
#include "util.h"

#include <random>

namespace librevna_math {
namespace util {

void unwrapPhase(std::vector<double> &phase, unsigned int start_index) {
    for (unsigned int i = start_index + 1; i < phase.size(); i++) {
        double diff = phase[i] - phase[i - 1];
        if (diff > M_PI) {
            phase[i] -= 2.0 * M_PI * std::floor((diff + M_PI) / (2.0 * M_PI));
        } else if (diff < -M_PI) {
            phase[i] += 2.0 * M_PI * std::floor((-diff + M_PI) / (2.0 * M_PI));
        }
    }
}

void linearRegression(const std::vector<double> &input, double &B_0, double &B_1) {
    if (input.size() < 2) {
        B_0 = input.empty() ? 0.0 : input[0];
        B_1 = 0.0;
        return;
    }
    double x_mean = (static_cast<double>(input.size()) - 1.0) / 2.0;
    double y_mean = std::accumulate(input.begin(), input.end(), 0.0) / static_cast<double>(input.size());
    double ss_xy = 0.0;
    for (unsigned int i = 0; i < input.size(); i++) {
        ss_xy += input[i] * static_cast<double>(i);
    }
    ss_xy -= static_cast<double>(input.size()) * x_mean * y_mean;
    double n = static_cast<double>(input.size() - 1);
    double ss_xx = (1.0 / 6.0) * n * (n + 1.0) * (2.0 * n + 1.0)
                   - static_cast<double>(input.size()) * x_mean * x_mean;

    B_1 = ss_xy / ss_xx;
    B_0 = y_mean - B_1 * x_mean;
}

std::complex<double> SparamToImpedance(std::complex<double> d, std::complex<double> Z0) {
    if (d != std::complex<double>(1.0, 0.0)) {
        return Z0 * (1.0 + d) / (1.0 - d);
    }
    return std::complex<double>(std::numeric_limits<double>::infinity(), 0.0);
}

std::complex<double> ImpedanceToSparam(std::complex<double> Z, std::complex<double> Z0) {
    if (std::isinf(Z.real()) || std::isinf(Z.imag())) {
        return std::complex<double>(1.0, 0.0);
    }
    return (Z - Z0) / (Z + Z0);
}

uint64_t randomU64(uint64_t max) {
    static std::random_device os_seed;
    static thread_local std::mt19937_64 generator(os_seed());
    std::uniform_int_distribution<uint64_t> distribute(0, max);
    return distribute(generator);
}

std::complex<double> findCenterOfCircle(const std::vector<std::complex<double>> &points) {
    constexpr int IterMAX = 99;
    double meanX = 0.0, meanY = 0.0;
    for (const auto &p : points) {
        meanX += p.real();
        meanY += p.imag();
    }
    meanX /= static_cast<double>(points.size());
    meanY /= static_cast<double>(points.size());

    double Mxx = 0.0, Myy = 0.0, Mxy = 0.0, Mxz = 0.0, Myz = 0.0, Mzz = 0.0;
    for (const auto &p : points) {
        double Xi = p.real() - meanX;
        double Yi = p.imag() - meanY;
        double Zi = Xi * Xi + Yi * Yi;

        Mxy += Xi * Yi;
        Mxx += Xi * Xi;
        Myy += Yi * Yi;
        Mxz += Xi * Zi;
        Myz += Yi * Zi;
        Mzz += Zi * Zi;
    }
    double invN = 1.0 / static_cast<double>(points.size());
    Mxx *= invN;
    Myy *= invN;
    Mxy *= invN;
    Mxz *= invN;
    Myz *= invN;
    Mzz *= invN;

    double Mz = Mxx + Myy;
    double Cov_xy = Mxx * Myy - Mxy * Mxy;
    double Var_z = Mzz - Mz * Mz;

    double A2 = 4.0 * Cov_xy - 3.0 * Mz * Mz - Mzz;
    double A1 = Var_z * Mz + 4.0 * Cov_xy * Mz - Mxz * Mxz - Myz * Myz;
    double A0 = Mxz * (Mxz * Myy - Myz * Mxy) + Myz * (Myz * Mxx - Mxz * Mxy) - Var_z * Cov_xy;
    double A22 = A2 + A2;

    double x = 0.0, y = A0;
    for (int iter = 0; iter < IterMAX; iter++) {
        double Dy = A1 + x * (A22 + 16.0 * x * x);
        double xnew = x - y / Dy;
        if ((xnew == x) || (!std::isfinite(xnew))) break;
        double ynew = A0 + xnew * (A1 + xnew * (A2 + 4.0 * xnew * xnew));
        if (std::abs(ynew) >= std::abs(y)) break;
        x = xnew;
        y = ynew;
    }

    double DET = x * x - x * Mz + Cov_xy;
    double Xcenter = (Mxz * (Myy - x) - Myz * Mxy) / DET / 2.0;
    double Ycenter = (Myz * (Mxx - x) - Mxz * Mxy) / DET / 2.0;

    return std::complex<double>(Xcenter + meanX, Ycenter + meanY);
}

std::complex<double> addTransmissionLine(std::complex<double> termination_reflection,
                                         double offset_impedance,
                                         double offset_delay,
                                         double offset_loss,
                                         double frequency) {
    // Nomenclature and formulas from https://loco.lab.asu.edu/loco-memos/edges_reports/report_20130807.pdf
    if (offset_delay == 0.0 && offset_loss == 0.0 && offset_impedance == 50.0) {
        return termination_reflection;
    }
    auto Gamma_T = termination_reflection;
    double f = frequency;
    double w = 2.0 * M_PI * f;
    double f_sqrt = std::sqrt(std::max(0.0, f) / 1e9);

    double loss_term = (w > 0.0 && offset_loss != 0.0) ? (offset_loss / (2.0 * w)) * f_sqrt : 0.0;
    std::complex<double> Z_c(offset_impedance + loss_term, -loss_term);
    double alpha_l = (offset_loss * offset_delay / (2.0 * offset_impedance)) * f_sqrt;
    std::complex<double> gamma_l(alpha_l, w * offset_delay + alpha_l);

    std::complex<double> Z_r(50.0, 0.0);
    auto Gamma_1 = (Z_c - Z_r) / (Z_c + Z_r);
    auto e2gl = std::exp(-2.0 * gamma_l);

    auto Gamma_i = (Gamma_1 * (1.0 - e2gl - Gamma_1 * Gamma_T) + e2gl * Gamma_T)
                   / (1.0 - Gamma_1 * (e2gl * Gamma_1 + Gamma_T * (1.0 - e2gl)));
    return Gamma_i;
}

std::complex<double> interpolateMagPhase(const std::complex<double> &from,
                                         const std::complex<double> &to,
                                         double alpha) {
    double magFrom = std::abs(from);
    double magTo = std::abs(to);
    double phaseFrom = std::arg(from);
    double phaseTo = std::arg(to);
    if (phaseTo - phaseFrom > M_PI) {
        phaseTo -= 2.0 * M_PI;
    } else if (phaseTo - phaseFrom < -M_PI) {
        phaseTo += 2.0 * M_PI;
    }
    double magInterp = magFrom * (1.0 - alpha) + magTo * alpha;
    double phaseInterp = phaseFrom * (1.0 - alpha) + phaseTo * alpha;
    return std::polar<double>(magInterp, phaseInterp);
}

}  // namespace util
}  // namespace librevna_math
