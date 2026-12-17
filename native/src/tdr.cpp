// Extracted and adapted from jankae/LibreVNA (GPL-3.0)
// Original: Software/PC_Application/LibreVNA-GUI/Traces/Math/tdr.cpp, windowfunction.cpp & Traces/trace.cpp
#include "tdr.h"
#include "fftcomplex.h"
#include "util.h"

#include <algorithm>
#include <cmath>
#include <stdexcept>

namespace librevna_math {

namespace {

constexpr double C_LIGHT = 299792458.0;

double besselI0(double x) {
    double sum = 1.0;
    double term = 1.0;
    double half_x = x * 0.5;
    for (int k = 1; k < 32; k++) {
        term *= (half_x / k);
        double t2 = term * term;
        sum += t2;
        if (t2 < sum * 1e-16) break;
    }
    return sum;
}

double windowFactor(WindowType type, double param, size_t n, size_t N) {
    if (N == 0) return 1.0;
    double dn = static_cast<double>(n);
    double dN = static_cast<double>(N);
    switch (type) {
        case WindowType::Rectangular:
            return 1.0;
        case WindowType::Hamming:
            return 25.0 / 46.0 - (21.0 / 46.0) * std::cos(2.0 * M_PI * dn / dN);
        case WindowType::Hann:
            return std::pow(std::sin(M_PI * dn / dN), 2.0);
        case WindowType::Blackman:
            return 0.42 - 0.5 * std::cos(2.0 * M_PI * dn / dN) + 0.08 * std::cos(4.0 * M_PI * dn / dN);
        case WindowType::Gaussian: {
            double sigma = param > 0.0 ? param : 0.4;
            double v = (dn - dN * 0.5) / (sigma * dN * 0.5);
            return std::exp(-0.5 * v * v);
        }
        case WindowType::Kaiser: {
            double beta = param >= 0.0 ? param : 6.0;
            double ratio = (2.0 * dn / dN) - 1.0;
            double arg = std::max(0.0, 1.0 - ratio * ratio);
            return besselI0(beta * std::sqrt(arg)) / besselI0(beta);
        }
    }
    return 1.0;
}

std::complex<double> interpComplex(const double *frequencies,
                                   const std::complex<double> *values,
                                   size_t count,
                                   double target) {
    if (target <= frequencies[0]) return values[0];
    if (target >= frequencies[count - 1]) return values[count - 1];
    const double *it = std::lower_bound(frequencies, frequencies + count, target);
    size_t hi = static_cast<size_t>(it - frequencies);
    if (hi == 0) return values[0];
    size_t lo = hi - 1;
    double denom = frequencies[hi] - frequencies[lo];
    double alpha = denom == 0.0 ? 0.0 : (target - frequencies[lo]) / denom;
    return values[lo] * (1.0 - alpha) + values[hi] * alpha;
}

}  // namespace

TDRResult computeTDR(const double *frequencies,
                     const std::complex<double> *s_values,
                     size_t count,
                     const TDRConfig &cfg) {
    if (count < 2) {
        throw std::runtime_error("TDR requires at least 2 frequency points");
    }
    TDRResult out;
    double stepSize = (frequencies[count - 1] - frequencies[0]) / static_cast<double>(count - 1);
    if (stepSize <= 0.0) {
        throw std::runtime_error("TDR requires strictly increasing frequencies");
    }

    std::vector<std::complex<double>> freqDomain;
    bool is_lowpass = (cfg.mode == TDRMode::LowpassImpulse || cfg.mode == TDRMode::LowpassStep);

    if (is_lowpass) {
        size_t steps = count;
        double firstStep = frequencies[0];
        if (firstStep <= 0.0) {
            firstStep = frequencies[1];
            steps--;
        }
        if (std::abs(firstStep * static_cast<double>(steps) - frequencies[count - 1]) > firstStep * 1e-3) {
            // Resample onto uniform harmonic grid matching LibreVNA tdr.cpp
            steps = static_cast<size_t>(std::max(2.0, std::floor(frequencies[count - 1] / firstStep)));
            stepSize = firstStep;
            // Cap to prevent pathological memory usage when f_start is tiny relative to f_stop
            constexpr size_t MAX_LOWPASS_STEPS = 16384;
            if (steps > MAX_LOWPASS_STEPS) {
                throw std::runtime_error("Lowpass TDR requires a harmonic grid (start frequency close to step size); use bandpass mode for this sweep");
            }
        }
        freqDomain.resize(2 * steps + 1);
        for (size_t i = 1; i <= steps; i++) {
            auto S = interpComplex(frequencies, s_values, count, stepSize * static_cast<double>(i));
            freqDomain[steps - i] = std::conj(S);
            freqDomain[steps + i] = S;
        }

        // Automatic DC extrapolation (LibreVNA tdr.cpp:382-431)
        std::vector<double> fs, mags, phases;
        double lastPhase = 0.0;
        size_t maxPts = std::max<size_t>(2, cfg.dc_extrap_points);
        for (size_t k = 0; k < count && fs.size() < maxPts; k++) {
            if (frequencies[k] <= 0.0) continue;
            double ph = std::arg(s_values[k]);
            if (!phases.empty()) {
                ph = lastPhase + std::remainder(ph - lastPhase, 2.0 * M_PI);
            }
            lastPhase = ph;
            fs.push_back(frequencies[k]);
            mags.push_back(std::abs(s_values[k]));
            phases.push_back(ph);
        }
        std::complex<double> DC;
        if (fs.size() < 2) {
            DC = freqDomain[steps + 1];
        } else {
            double meanF = 0.0, meanMag = 0.0, meanPh = 0.0;
            for (size_t k = 0; k < fs.size(); k++) {
                meanF += fs[k];
                meanMag += mags[k];
                meanPh += phases[k];
            }
            double inv = 1.0 / static_cast<double>(fs.size());
            meanF *= inv;
            meanMag *= inv;
            meanPh *= inv;
            double sFF = 0.0, sFMag = 0.0, sFPh = 0.0;
            for (size_t k = 0; k < fs.size(); k++) {
                double dF = fs[k] - meanF;
                sFF += dF * dF;
                sFMag += dF * (mags[k] - meanMag);
                sFPh += dF * (phases[k] - meanPh);
            }
            double absDC = sFF > 0.0 ? (meanMag - (sFMag / sFF) * meanF) : meanMag;
            double phDC = sFF > 0.0 ? (meanPh - (sFPh / sFF) * meanF) : meanPh;
            DC = std::polar(absDC, phDC);
        }
        // DC of real time-domain signal is real
        DC = std::complex<double>(DC.real(), 0.0);
        freqDomain[steps] = DC;
        out.dc_value = DC;
    } else {
        freqDomain.assign(s_values, s_values + count);
    }

    // Apply window and normalize coherent gain so impulse amplitude stays calibrated
    double winSum = 0.0;
    size_t unpadded = freqDomain.size();
    for (size_t i = 0; i < unpadded; i++) {
        double w = windowFactor(cfg.window, cfg.window_param, i, unpadded > 1 ? unpadded - 1 : 1);
        freqDomain[i] *= w;
        winSum += w;
    }

    // Zero-pad to power-of-two >= min_fft_size for fast Radix-2 FFT
    size_t fftSize = 1;
    size_t targetSize = std::max(cfg.min_fft_size, unpadded * 2);
    while (fftSize < targetSize) fftSize <<= 1;
    size_t padTotal = fftSize - unpadded;
    size_t padLeft = padTotal / 2;
    size_t padRight = padTotal - padLeft;

    std::vector<std::complex<double>> padded;
    padded.reserve(fftSize);
    padded.insert(padded.end(), padLeft, {0.0, 0.0});
    padded.insert(padded.end(), freqDomain.begin(), freqDomain.end());
    padded.insert(padded.end(), padRight, {0.0, 0.0});

    Fft::shift(padded, true);
    Fft::transform(padded, true);  // inverse FFT (unnormalized)
    Fft::shift(padded, false);

    double dt = 1.0 / (stepSize * static_cast<double>(fftSize));
    double norm = winSum > 0.0 ? (1.0 / winSum) : (1.0 / static_cast<double>(fftSize));
    double step_scale = 1.0 / static_cast<double>(fftSize);

    out.time_s.resize(fftSize);
    out.distance_m.resize(fftSize);
    out.impulse.resize(fftSize);
    out.step_rho.resize(fftSize);
    out.impedance_ohm.resize(fftSize);

    // Output time centered at 0 (matches LibreVNA tdr.cpp:467)
    int half = static_cast<int>(fftSize / 2);
    double running = 0.0;
    double step_gain = winSum > 0.0 ? (static_cast<double>(unpadded) / winSum) : 1.0;
    for (size_t i = 0; i < fftSize; i++) {
        double t = dt * static_cast<double>(static_cast<int>(i) - half);
        out.time_s[i] = t;
        out.distance_m[i] = t * C_LIGHT * cfg.velocity_factor * 0.5;
        out.impulse[i] = padded[i] * norm;
        if (is_lowpass) {
            running += padded[i].real() * step_scale * step_gain;
            double rho = std::clamp(running, -0.999999, 0.999999);
            out.step_rho[i] = rho;
            out.impedance_ohm[i] = std::clamp(cfg.z0 * (1.0 + rho) / (1.0 - rho), 0.0, 1000.0);
        } else {
            out.step_rho[i] = std::abs(out.impulse[i]);
            out.impedance_ohm[i] = cfg.z0;
        }
    }

    double span = frequencies[count - 1] - frequencies[0] + stepSize;
    out.resolution_m = (C_LIGHT * cfg.velocity_factor) / (2.0 * span);
    out.range_m = (C_LIGHT * cfg.velocity_factor) / (2.0 * stepSize);
    return out;
}

std::vector<double> computeGroupDelay(const double *frequencies,
                                      const std::complex<double> *s_values,
                                      size_t count,
                                      unsigned int aperture) {
    std::vector<double> gd(count, 0.0);
    if (count < 2) return gd;
    unsigned int win = std::max(2U, aperture);
    if (win > count) win = static_cast<unsigned int>(count);

    std::vector<double> phases(count);
    for (size_t i = 0; i < count; i++) {
        phases[i] = std::arg(s_values[i]);
    }
    util::unwrapPhase(phases, 0);

    for (size_t i = 0; i < count; i++) {
        size_t start = 0;
        if (i > win / 2) {
            start = i - win / 2;
        }
        if (start + win > count) {
            start = count - win;
        }
        std::vector<double> sub(phases.begin() + static_cast<ptrdiff_t>(start),
                                phases.begin() + static_cast<ptrdiff_t>(start + win));
        double b0 = 0.0, b1 = 0.0;
        util::linearRegression(sub, b0, b1);
        double df = (frequencies[start + win - 1] - frequencies[start]) / static_cast<double>(win - 1);
        gd[i] = (df > 0.0) ? (-b1 / (2.0 * M_PI * df)) : 0.0;
    }
    return gd;
}

}  // namespace librevna_math
