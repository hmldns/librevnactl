// Extracted and adapted from jankae/LibreVNA (GPL-3.0)
// Original: Software/PC_Application/LibreVNA-GUI/VNA/Deembedding/portextension.h & impedancerenormalization.h
#pragma once

#include <complex>
#include <cstddef>

namespace librevna_math {

struct PortExtensionConfig {
    unsigned int port = 1;        // 1 or 2
    double delay_s = 0.0;         // one-way electrical delay in seconds
    double dc_loss_db = 0.0;      // one-way DC loss in dB
    double loss_db = 0.0;         // one-way skin-effect loss in dB at ref_freq_hz
    double ref_freq_hz = 0.0;     // reference frequency for skin-effect loss (Hz)
    double velocity_factor = 0.66;
};

struct PortExtensionFitResult {
    double delay_s = 0.0;
    double dc_loss_db = 0.0;
    double loss_db = 0.0;
    double ref_freq_hz = 0.0;
};

void applyPortExtension2Port(const PortExtensionConfig &cfg,
                             const double *frequencies,
                             std::complex<double> *s11,
                             std::complex<double> *s21,
                             std::complex<double> *s12,
                             std::complex<double> *s22,
                             size_t count);

// Auto-fit one-way delay & loss from a reflection measurement (S11 or S22) of an open/short at port extension end.
// If standard_s11 is non-null (length count), divides out non-ideal calkit standard reflection first.
PortExtensionFitResult autoFitPortExtension(const double *frequencies,
                                            const std::complex<double> *reflection,
                                            size_t count,
                                            const std::complex<double> *standard_s11 = nullptr);

// Renormalize 2-port S-parameters from z0_old to z0_new (Ohms).
void renormalizeImpedance2Port(double z0_old,
                               double z0_new,
                               std::complex<double> *s11,
                               std::complex<double> *s21,
                               std::complex<double> *s12,
                               std::complex<double> *s22,
                               size_t count);

}  // namespace librevna_math
