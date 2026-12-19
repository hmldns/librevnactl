// C ABI for librevna_math — extracted Qt-free C++17 math core from jankae/LibreVNA (GPL-3.0)
#pragma once

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#if defined(__GNUC__) || defined(__clang__)
#define LVNA_API __attribute__((visibility("default")))
#else
#define LVNA_API
#endif

typedef struct lvna_cal lvna_cal_t;

// Error handling (thread-local message for last failed call)
LVNA_API const char *lvna_last_error(void);
LVNA_API void lvna_free_string(char *str);

// Calibration object lifecycle
LVNA_API lvna_cal_t *lvna_cal_create(void);
LVNA_API void lvna_cal_destroy(lvna_cal_t *cal);

// Format-3 .cal JSON load/save (returns 0 on success, -1 on error)
LVNA_API int lvna_cal_from_json(lvna_cal_t *cal, const char *json_str);
LVNA_API char *lvna_cal_to_json(const lvna_cal_t *cal, int indent);

// Calkit & metadata
LVNA_API int lvna_cal_set_calkit_json(lvna_cal_t *cal, const char *calkit_json);
LVNA_API char *lvna_cal_get_calkit_json(const lvna_cal_t *cal, int indent);
LVNA_API int lvna_cal_set_device(lvna_cal_t *cal, const char *serial);
LVNA_API int lvna_cal_clear_measurements(lvna_cal_t *cal);

// Add/replace measurements interactively (complex arrays are interleaved [re0, im0, re1, im1, ...])
LVNA_API int lvna_cal_set_oneport(lvna_cal_t *cal,
                                  const char *meas_type,
                                  unsigned int port,
                                  uint64_t standard_id,
                                  int64_t timestamp,
                                  const double *frequencies,
                                  const double *s_re_im,
                                  size_t count,
                                  int append);

LVNA_API int lvna_cal_set_twoport(lvna_cal_t *cal,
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
                                  int append);

LVNA_API int lvna_cal_set_isolation_2port(lvna_cal_t *cal,
                                          int64_t timestamp,
                                          const double *frequencies,
                                          const double *s21_re_im,
                                          const double *s12_re_im,
                                          size_t count);

// Optional Unknown Through (SOLR) options: approximate delay hint in picoseconds (0 = auto-estimate)
// and global 180-deg phase branch flip (0 = automatic, 1 = invert sign).
LVNA_API int lvna_cal_set_solr_options(lvna_cal_t *cal, double delay_hint_ps, int flip_phase);

// Compute calibration error terms for type ("OSL", "SOLT", "SOLR", "ThroughNormalization", "TRL", "None")
// ports array contains 1-indexed port numbers (e.g. {1} or {1, 2})
LVNA_API int lvna_cal_compute(lvna_cal_t *cal,
                              const char *cal_type,
                              const unsigned int *ports,
                              size_t n_ports);

// Query calibration info & computed error terms as JSON strings (caller frees via lvna_free_string)
LVNA_API char *lvna_cal_info_json(const lvna_cal_t *cal);
LVNA_API char *lvna_cal_error_terms_json(const lvna_cal_t *cal);

// Returns interpolation code: 0=none, 1=unchanged, 2=exact, 3=interpolated, 4=extrapolated
LVNA_API int lvna_cal_interpolation(const lvna_cal_t *cal, const double *frequencies, size_t count);

// In-place vectorized 2-port correction on interleaved complex128 buffers (any sXX pointer may be NULL)
LVNA_API int lvna_cal_correct_2port(const lvna_cal_t *cal,
                                    const double *frequencies,
                                    double *s11_re_im,
                                    double *s21_re_im,
                                    double *s12_re_im,
                                    double *s22_re_im,
                                    size_t count);

// De-embedding: Port Extension & Impedance Renormalization
LVNA_API int lvna_port_extension_apply_2port(unsigned int port,
                                             double delay_s,
                                             double dc_loss_db,
                                             double loss_db,
                                             double ref_freq_hz,
                                             const double *frequencies,
                                             double *s11_re_im,
                                             double *s21_re_im,
                                             double *s12_re_im,
                                             double *s22_re_im,
                                             size_t count);

LVNA_API int lvna_port_extension_autofit(const double *frequencies,
                                         const double *refl_re_im,
                                         const double *std_re_im,  // optional, may be NULL
                                         size_t count,
                                         double *out_delay_s,
                                         double *out_dc_loss_db,
                                         double *out_loss_db,
                                         double *out_ref_freq_hz);

LVNA_API int lvna_impedance_renorm_2port(double z0_old,
                                         double z0_new,
                                         double *s11_re_im,
                                         double *s21_re_im,
                                         double *s12_re_im,
                                         double *s22_re_im,
                                         size_t count);

// TDR (returns JSON object with time_s, distance_m, impulse_re, impulse_im, step_rho, impedance_ohm, resolution_m, range_m)
// mode: 0=bandpass, 1=lowpass_impulse, 2=lowpass_step
// window: 0=rect, 1=hamming, 2=hann, 3=blackman, 4=gaussian, 5=kaiser
LVNA_API char *lvna_tdr_json(const double *frequencies,
                             const double *s_re_im,
                             size_t count,
                             int mode,
                             int window,
                             double window_param,
                             size_t dc_extrap_points,
                             size_t min_fft_size,
                             double velocity_factor,
                             double z0);

// Group delay (seconds) into caller-allocated out_gd array of length count
LVNA_API int lvna_group_delay(const double *frequencies,
                              const double *s_re_im,
                              size_t count,
                              unsigned int aperture,
                              double *out_gd);

#ifdef __cplusplus
}
#endif
