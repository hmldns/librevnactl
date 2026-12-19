// C ABI implementation for librevna_math (GPL-3.0)
#include "librevna_math.h"

#include "calibration.h"
#include "deembedding.h"
#include "tdr.h"

#include <complex>
#include <cstdlib>
#include <cstring>
#include <exception>
#include <string>
#include <vector>

using namespace librevna_math;

struct lvna_cal {
    Calibration impl;
};

namespace {

thread_local std::string g_last_error;

void setError(const std::string &msg) {
    g_last_error = msg;
}

char *dupString(const std::string &s) {
    char *out = static_cast<char *>(std::malloc(s.size() + 1));
    if (!out) {
        setError("out of memory");
        return nullptr;
    }
    std::memcpy(out, s.data(), s.size() + 1);
    return out;
}

std::complex<double> *asComplex(double *buf) {
    return reinterpret_cast<std::complex<double> *>(buf);
}

const std::complex<double> *asConstComplex(const double *buf) {
    return reinterpret_cast<const std::complex<double> *>(buf);
}

}  // namespace

extern "C" {

const char *lvna_last_error(void) {
    return g_last_error.c_str();
}

void lvna_free_string(char *str) {
    std::free(str);
}

lvna_cal_t *lvna_cal_create(void) {
    try {
        return new lvna_cal();
    } catch (const std::exception &e) {
        setError(e.what());
        return nullptr;
    }
}

void lvna_cal_destroy(lvna_cal_t *cal) {
    delete cal;
}

int lvna_cal_from_json(lvna_cal_t *cal, const char *json_str) {
    if (!cal || !json_str) {
        setError("null pointer");
        return -1;
    }
    try {
        auto j = nlohmann::json::parse(json_str);
        cal->impl.fromJSON(j);
        return 0;
    } catch (const std::exception &e) {
        setError(e.what());
        return -1;
    }
}

char *lvna_cal_to_json(const lvna_cal_t *cal, int indent) {
    if (!cal) {
        setError("null calibration");
        return nullptr;
    }
    try {
        auto j = cal->impl.toJSON();
        std::string s = indent >= 0 ? j.dump(indent) : j.dump();
        return dupString(s);
    } catch (const std::exception &e) {
        setError(e.what());
        return nullptr;
    }
}

int lvna_cal_set_calkit_json(lvna_cal_t *cal, const char *calkit_json) {
    if (!cal || !calkit_json) {
        setError("null pointer");
        return -1;
    }
    try {
        Calkit kit;
        kit.fromJSON(nlohmann::json::parse(calkit_json));
        cal->impl.setCalkit(std::move(kit));
        return 0;
    } catch (const std::exception &e) {
        setError(e.what());
        return -1;
    }
}

char *lvna_cal_get_calkit_json(const lvna_cal_t *cal, int indent) {
    if (!cal) {
        setError("null calibration");
        return nullptr;
    }
    try {
        auto j = cal->impl.calkit().toJSON();
        std::string s = indent >= 0 ? j.dump(indent) : j.dump();
        return dupString(s);
    } catch (const std::exception &e) {
        setError(e.what());
        return nullptr;
    }
}

int lvna_cal_set_device(lvna_cal_t *cal, const char *serial) {
    if (!cal || !serial) {
        setError("null pointer");
        return -1;
    }
    cal->impl.setDeviceSerial(serial);
    return 0;
}

int lvna_cal_clear_measurements(lvna_cal_t *cal) {
    if (!cal) {
        setError("null calibration");
        return -1;
    }
    cal->impl.clearMeasurements();
    return 0;
}

int lvna_cal_set_oneport(lvna_cal_t *cal,
                         const char *meas_type,
                         unsigned int port,
                         uint64_t standard_id,
                         int64_t timestamp,
                         const double *frequencies,
                         const double *s_re_im,
                         size_t count,
                         int append) {
    if (!cal || !meas_type || !frequencies || !s_re_im || count == 0) {
        setError("invalid argument");
        return -1;
    }
    try {
        CalMeasurement m;
        m.type = measTypeFromString(meas_type);
        if (!m.isOnePort()) {
            setError("measurement type is not a 1-port standard");
            return -1;
        }
        m.port = port;
        m.standard_id = standard_id;
        m.timestamp = timestamp;
        m.oneport_points.reserve(count);
        const auto *vals = asConstComplex(s_re_im);
        for (size_t i = 0; i < count; i++) {
            m.oneport_points.push_back({frequencies[i], vals[i]});
        }
        if (append) {
            cal->impl.addMeasurement(std::move(m));
        } else {
            cal->impl.setMeasurement(std::move(m));
        }
        return 0;
    } catch (const std::exception &e) {
        setError(e.what());
        return -1;
    }
}

int lvna_cal_set_twoport(lvna_cal_t *cal,
                         const char *meas_type,
                         unsigned int port1,
                         unsigned int port2,
                         uint64_t standard_id,
                         int64_t timestamp,
                         int reverse_standard,
                         const double *frequencies,
                         const double *s11_re_im,
                         const double *s21_re_im,
                         const double *s12_re_im,
                         const double *s22_re_im,
                         size_t count,
                         int append) {
    if (!cal || !meas_type || !frequencies || !s11_re_im || !s21_re_im || !s12_re_im || !s22_re_im || count == 0) {
        setError("invalid argument");
        return -1;
    }
    try {
        CalMeasurement m;
        m.type = measTypeFromString(meas_type);
        if (!m.isTwoPort()) {
            setError("measurement type is not a 2-port standard");
            return -1;
        }
        m.port1 = port1;
        m.port2 = port2;
        m.standard_id = standard_id;
        m.timestamp = timestamp;
        m.reverseStandard = (reverse_standard != 0);
        m.twoport_points.reserve(count);
        const auto *p11 = asConstComplex(s11_re_im);
        const auto *p21 = asConstComplex(s21_re_im);
        const auto *p12 = asConstComplex(s12_re_im);
        const auto *p22 = asConstComplex(s22_re_im);
        for (size_t i = 0; i < count; i++) {
            m.twoport_points.emplace_back(frequencies[i], Sparam(p11[i], p12[i], p21[i], p22[i]));
        }
        if (append) {
            cal->impl.addMeasurement(std::move(m));
        } else {
            cal->impl.setMeasurement(std::move(m));
        }
        return 0;
    } catch (const std::exception &e) {
        setError(e.what());
        return -1;
    }
}

int lvna_cal_set_isolation_2port(lvna_cal_t *cal,
                                 int64_t timestamp,
                                 const double *frequencies,
                                 const double *s21_re_im,
                                 const double *s12_re_im,
                                 size_t count) {
    if (!cal || !frequencies || !s21_re_im || !s12_re_im || count == 0) {
        setError("invalid argument");
        return -1;
    }
    try {
        CalMeasurement m;
        m.type = MeasType::Isolation;
        m.timestamp = timestamp;
        m.isolation_points.reserve(count);
        const auto *p21 = asConstComplex(s21_re_im);
        const auto *p12 = asConstComplex(s12_re_im);
        for (size_t i = 0; i < count; i++) {
            IsolationDatapoint dp;
            dp.frequency = frequencies[i];
            dp.S = {
                {Complex(0.0, 0.0), p12[i]},
                {p21[i], Complex(0.0, 0.0)},
            };
            m.isolation_points.push_back(std::move(dp));
        }
        cal->impl.setMeasurement(std::move(m));
        return 0;
    } catch (const std::exception &e) {
        setError(e.what());
        return -1;
    }
}

int lvna_cal_set_solr_options(lvna_cal_t *cal, double delay_hint_ps, int flip_phase) {
    if (!cal) {
        setError("null pointer");
        return -1;
    }
    try {
        cal->impl.setSolrOptions(delay_hint_ps, flip_phase != 0);
        return 0;
    } catch (const std::exception &e) {
        setError(e.what());
        return -1;
    }
}

int lvna_cal_compute(lvna_cal_t *cal,
                     const char *cal_type,
                     const unsigned int *ports,
                     size_t n_ports) {
    if (!cal || !cal_type) {
        setError("null pointer");
        return -1;
    }
    try {
        CalType ct = calTypeFromString(cal_type);
        std::vector<unsigned int> port_vec;
        if (ports && n_ports > 0) {
            port_vec.assign(ports, ports + n_ports);
        }
        cal->impl.compute(ct, port_vec);
        return 0;
    } catch (const std::exception &e) {
        setError(e.what());
        return -1;
    }
}

char *lvna_cal_info_json(const lvna_cal_t *cal) {
    if (!cal) {
        setError("null calibration");
        return nullptr;
    }
    try {
        return dupString(cal->impl.infoJSON().dump());
    } catch (const std::exception &e) {
        setError(e.what());
        return nullptr;
    }
}

char *lvna_cal_error_terms_json(const lvna_cal_t *cal) {
    if (!cal) {
        setError("null calibration");
        return nullptr;
    }
    try {
        return dupString(cal->impl.errorTermsJSON().dump());
    } catch (const std::exception &e) {
        setError(e.what());
        return nullptr;
    }
}

int lvna_cal_interpolation(const lvna_cal_t *cal, const double *frequencies, size_t count) {
    if (!cal || !frequencies) return 0;
    return static_cast<int>(cal->impl.getInterpolation(frequencies, count));
}

int lvna_cal_correct_2port(const lvna_cal_t *cal,
                           const double *frequencies,
                           double *s11_re_im,
                           double *s21_re_im,
                           double *s12_re_im,
                           double *s22_re_im,
                           size_t count) {
    if (!cal || !frequencies) {
        setError("null pointer");
        return -1;
    }
    try {
        cal->impl.correctSweep2Port(frequencies,
                                    asComplex(s11_re_im),
                                    asComplex(s21_re_im),
                                    asComplex(s12_re_im),
                                    asComplex(s22_re_im),
                                    count);
        return 0;
    } catch (const std::exception &e) {
        setError(e.what());
        return -1;
    }
}

int lvna_port_extension_apply_2port(unsigned int port,
                                    double delay_s,
                                    double dc_loss_db,
                                    double loss_db,
                                    double ref_freq_hz,
                                    const double *frequencies,
                                    double *s11_re_im,
                                    double *s21_re_im,
                                    double *s12_re_im,
                                    double *s22_re_im,
                                    size_t count) {
    if (!frequencies) {
        setError("null frequencies");
        return -1;
    }
    try {
        PortExtensionConfig cfg;
        cfg.port = port;
        cfg.delay_s = delay_s;
        cfg.dc_loss_db = dc_loss_db;
        cfg.loss_db = loss_db;
        cfg.ref_freq_hz = ref_freq_hz;
        applyPortExtension2Port(cfg, frequencies,
                                asComplex(s11_re_im),
                                asComplex(s21_re_im),
                                asComplex(s12_re_im),
                                asComplex(s22_re_im),
                                count);
        return 0;
    } catch (const std::exception &e) {
        setError(e.what());
        return -1;
    }
}

int lvna_port_extension_autofit(const double *frequencies,
                                const double *refl_re_im,
                                const double *std_re_im,
                                size_t count,
                                double *out_delay_s,
                                double *out_dc_loss_db,
                                double *out_loss_db,
                                double *out_ref_freq_hz) {
    if (!frequencies || !refl_re_im) {
        setError("null pointer");
        return -1;
    }
    try {
        auto res = autoFitPortExtension(frequencies, asConstComplex(refl_re_im), count,
                                        std_re_im ? asConstComplex(std_re_im) : nullptr);
        if (out_delay_s) *out_delay_s = res.delay_s;
        if (out_dc_loss_db) *out_dc_loss_db = res.dc_loss_db;
        if (out_loss_db) *out_loss_db = res.loss_db;
        if (out_ref_freq_hz) *out_ref_freq_hz = res.ref_freq_hz;
        return 0;
    } catch (const std::exception &e) {
        setError(e.what());
        return -1;
    }
}

int lvna_impedance_renorm_2port(double z0_old,
                                double z0_new,
                                double *s11_re_im,
                                double *s21_re_im,
                                double *s12_re_im,
                                double *s22_re_im,
                                size_t count) {
    try {
        renormalizeImpedance2Port(z0_old, z0_new,
                                  asComplex(s11_re_im),
                                  asComplex(s21_re_im),
                                  asComplex(s12_re_im),
                                  asComplex(s22_re_im),
                                  count);
        return 0;
    } catch (const std::exception &e) {
        setError(e.what());
        return -1;
    }
}

char *lvna_tdr_json(const double *frequencies,
                    const double *s_re_im,
                    size_t count,
                    int mode,
                    int window,
                    double window_param,
                    size_t dc_extrap_points,
                    size_t min_fft_size,
                    double velocity_factor,
                    double z0) {
    if (!frequencies || !s_re_im) {
        setError("null pointer");
        return nullptr;
    }
    try {
        TDRConfig cfg;
        cfg.mode = static_cast<TDRMode>(mode);
        cfg.window = static_cast<WindowType>(window);
        cfg.window_param = window_param;
        cfg.dc_extrap_points = dc_extrap_points;
        cfg.min_fft_size = min_fft_size;
        cfg.velocity_factor = velocity_factor;
        cfg.z0 = z0;
        auto res = computeTDR(frequencies, asConstComplex(s_re_im), count, cfg);
        nlohmann::json j;
        j["time_s"] = res.time_s;
        j["distance_m"] = res.distance_m;
        std::vector<double> imp_re(res.impulse.size()), imp_im(res.impulse.size());
        for (size_t i = 0; i < res.impulse.size(); i++) {
            imp_re[i] = res.impulse[i].real();
            imp_im[i] = res.impulse[i].imag();
        }
        j["impulse_re"] = std::move(imp_re);
        j["impulse_im"] = std::move(imp_im);
        j["step_rho"] = res.step_rho;
        j["impedance_ohm"] = res.impedance_ohm;
        j["dc_value"] = {res.dc_value.real(), res.dc_value.imag()};
        j["resolution_m"] = res.resolution_m;
        j["range_m"] = res.range_m;
        return dupString(j.dump());
    } catch (const std::exception &e) {
        setError(e.what());
        return nullptr;
    }
}

int lvna_group_delay(const double *frequencies,
                     const double *s_re_im,
                     size_t count,
                     unsigned int aperture,
                     double *out_gd) {
    if (!frequencies || !s_re_im || !out_gd) {
        setError("null pointer");
        return -1;
    }
    try {
        auto gd = computeGroupDelay(frequencies, asConstComplex(s_re_im), count, aperture);
        std::memcpy(out_gd, gd.data(), gd.size() * sizeof(double));
        return 0;
    } catch (const std::exception &e) {
        setError(e.what());
        return -1;
    }
}

}  // extern "C"
