// Extracted and adapted from jankae/LibreVNA (GPL-3.0)
// Original: Software/PC_Application/LibreVNA-GUI/VNA/Deembedding/portextension.cpp & impedancerenormalization.cpp
#include "deembedding.h"
#include "parameters.h"
#include "util.h"

#include <cmath>
#include <stdexcept>
#include <vector>

namespace librevna_math {

void applyPortExtension2Port(const PortExtensionConfig &cfg,
                             const double *frequencies,
                             std::complex<double> *s11,
                             std::complex<double> *s21,
                             std::complex<double> *s12,
                             std::complex<double> *s22,
                             size_t count) {
    if (cfg.port != 1 && cfg.port != 2) {
        throw std::runtime_error("PortExtension port must be 1 or 2");
    }
    if (cfg.delay_s == 0.0 && cfg.dc_loss_db == 0.0 && cfg.loss_db == 0.0) {
        return;
    }
    for (size_t k = 0; k < count; k++) {
        double f = frequencies[k];
        double phase = -2.0 * M_PI * cfg.delay_s * f;
        double db_atten = cfg.dc_loss_db;
        if (cfg.ref_freq_hz > 0.0 && f >= 0.0) {
            db_atten += cfg.loss_db * std::sqrt(f / cfg.ref_freq_hz);
        }
        double att = std::pow(10.0, -db_atten / 20.0);
        auto corr = std::polar<double>(att, phase);
        auto corr2 = corr * corr;

        if (cfg.port == 1) {
            if (s11) s11[k] /= corr2;
            if (s21) s21[k] /= corr;
            if (s12) s12[k] /= corr;
        } else {
            if (s22) s22[k] /= corr2;
            if (s21) s21[k] /= corr;
            if (s12) s12[k] /= corr;
        }
    }
}

PortExtensionFitResult autoFitPortExtension(const double *frequencies,
                                            const std::complex<double> *reflection,
                                            size_t count,
                                            const std::complex<double> *standard_s11) {
    if (count < 2) {
        throw std::runtime_error("PortExtension auto-fit requires at least 2 points");
    }
    double last_phase = 0.0;
    double phasediff_sum = 0.0;
    std::vector<double> att_x;
    std::vector<double> att_y;
    att_x.reserve(count);
    att_y.reserve(count);
    double avg_x = 0.0;
    double avg_y = 0.0;
    double f_max = frequencies[count - 1];
    if (f_max <= 0.0) {
        throw std::runtime_error("PortExtension auto-fit requires positive stop frequency");
    }

    for (size_t k = 0; k < count; k++) {
        auto refl = reflection[k];
        if (standard_s11) {
            refl /= standard_s11[k];
        }
        double phase = std::arg(refl);
        if (k == 0) {
            last_phase = phase;
        } else {
            double phasediff = phase - last_phase;
            last_phase = phase;
            if (phasediff > M_PI) {
                phasediff -= 2.0 * M_PI;
            } else if (phasediff <= -M_PI) {
                phasediff += 2.0 * M_PI;
            }
            phasediff_sum += phasediff;
        }
        double x = std::sqrt(std::max(0.0, frequencies[k]) / f_max);
        double y = util::SparamTodB(std::max(std::abs(refl), 1e-15));
        att_x.push_back(x);
        att_y.push_back(y);
        avg_x += x;
        avg_y += y;
    }

    double avg_phase_step = phasediff_sum / static_cast<double>(count - 1);
    double freq_diff = (frequencies[count - 1] - frequencies[0]) / static_cast<double>(count - 1);
    double delay = -avg_phase_step / (2.0 * M_PI * freq_diff);
    delay /= 2.0;  // measured round-trip -> one-way delay

    avg_x /= static_cast<double>(count);
    avg_y /= static_cast<double>(count);
    double sum_top = 0.0;
    double sum_bottom = 0.0;
    for (size_t k = 0; k < count; k++) {
        double dx = att_x[k] - avg_x;
        sum_top += dx * (att_y[k] - avg_y);
        sum_bottom += dx * dx;
    }
    double beta = sum_bottom > 0.0 ? (sum_top / sum_bottom) : 0.0;
    double alpha = avg_y - beta * avg_x;

    PortExtensionFitResult res;
    res.delay_s = delay;
    res.dc_loss_db = -alpha / 2.0;
    res.loss_db = -beta / 2.0;
    res.ref_freq_hz = f_max;
    return res;
}

void renormalizeImpedance2Port(double z0_old,
                               double z0_new,
                               std::complex<double> *s11,
                               std::complex<double> *s21,
                               std::complex<double> *s12,
                               std::complex<double> *s22,
                               size_t count) {
    if (z0_old <= 0.0 || z0_new <= 0.0) {
        throw std::runtime_error("Impedance values must be positive");
    }
    if (std::abs(z0_old - z0_new) < 1e-12) {
        return;
    }
    Complex z_old(z0_old, 0.0);
    Complex z_new(z0_new, 0.0);
    for (size_t k = 0; k < count; k++) {
        Sparam s(s11 ? s11[k] : Complex(0.0, 0.0),
                 s12 ? s12[k] : Complex(0.0, 0.0),
                 s21 ? s21[k] : Complex(0.0, 0.0),
                 s22 ? s22[k] : Complex(0.0, 0.0));
        Zparam z(s, z_old);
        Sparam sn(z, z_new);
        if (s11) s11[k] = sn.get(1, 1);
        if (s12) s12[k] = sn.get(1, 2);
        if (s21) s21[k] = sn.get(2, 1);
        if (s22) s22[k] = sn.get(2, 2);
    }
}

}  // namespace librevna_math
