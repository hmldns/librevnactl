// Extracted and adapted from jankae/LibreVNA (GPL-3.0)
// Original: Software/PC_Application/LibreVNA-GUI/Traces/Math/tdr.cpp, windowfunction.cpp & Traces/trace.cpp
#pragma once

#include <complex>
#include <cstddef>
#include <vector>

namespace librevna_math {

enum class WindowType {
    Rectangular = 0,
    Hamming = 1,
    Hann = 2,
    Blackman = 3,
    Gaussian = 4,
    Kaiser = 5,
};

enum class TDRMode {
    Bandpass = 0,
    LowpassImpulse = 1,
    LowpassStep = 2,
};

struct TDRConfig {
    TDRMode mode = TDRMode::Bandpass;
    WindowType window = WindowType::Hann;
    double window_param = 6.0;  // sigma for Gaussian (default 0.4), beta for Kaiser (default 6.0)
    size_t dc_extrap_points = 5;
    size_t min_fft_size = 4096;
    double velocity_factor = 0.66;
    double z0 = 50.0;
};

struct TDRResult {
    std::vector<double> time_s;
    std::vector<double> distance_m;
    std::vector<std::complex<double>> impulse;
    std::vector<double> step_rho;
    std::vector<double> impedance_ohm;
    std::complex<double> dc_value{0.0, 0.0};
    double resolution_m = 0.0;
    double range_m = 0.0;
};

TDRResult computeTDR(const double *frequencies,
                     const std::complex<double> *s_values,
                     size_t count,
                     const TDRConfig &cfg);

// LibreVNA group delay: linear regression of unwrapped phase over centered window of `aperture` points.
std::vector<double> computeGroupDelay(const double *frequencies,
                                      const std::complex<double> *s_values,
                                      size_t count,
                                      unsigned int aperture = 5);

}  // namespace librevna_math
