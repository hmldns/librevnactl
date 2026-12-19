// Comprehensive native C++17 verification tests for librevna_math
#include "calibration.h"
#include "deembedding.h"
#include "librevna_math.h"
#include "parameters.h"
#include "tdr.h"
#include "touchstone.h"
#include "util.h"

#include <chrono>
#include <cmath>
#include <complex>
#include <fstream>
#include <iostream>
#include <sstream>
#include <stdexcept>
#include <vector>

using namespace librevna_math;

namespace {

void require(bool cond, const std::string &msg) {
    if (!cond) {
        throw std::runtime_error("TEST FAILED: " + msg);
    }
}

void requireNear(std::complex<double> a, std::complex<double> b, double tol, const std::string &msg) {
    double err = std::abs(a - b);
    if (!std::isfinite(err) || err > tol) {
        std::ostringstream oss;
        oss << msg << ": got (" << a.real() << "," << a.imag() << ") expected ("
            << b.real() << "," << b.imag() << ") err=" << err << " tol=" << tol;
        throw std::runtime_error("TEST FAILED: " + oss.str());
    }
}

void requireNearDouble(double a, double b, double tol, const std::string &msg) {
    double err = std::abs(a - b);
    if (!std::isfinite(err) || err > tol) {
        std::ostringstream oss;
        oss << msg << ": got " << a << " expected " << b << " err=" << err << " tol=" << tol;
        throw std::runtime_error("TEST FAILED: " + oss.str());
    }
}

// Forward-simulate 12-term VNA measurement of a 2-port DUT given arbitrary error terms
Sparam forward12Term(const Sparam &dut,
                     Complex e00, Complex e11, Complex e10e01, Complex e22, Complex e10e32, Complex e30,
                     Complex e33, Complex e22p, Complex e23e32, Complex e11p, Complex e23e01, Complex e03) {
    auto s11 = dut.get(1, 1), s12 = dut.get(1, 2), s21 = dut.get(2, 1), s22 = dut.get(2, 2);
    auto delta = s11 * s22 - s12 * s21;

    auto d_fwd = 1.0 - e11 * s11 - e22 * s22 + e11 * e22 * delta;
    auto m11 = e00 + e10e01 * (s11 - e22 * delta) / d_fwd;
    auto m21 = e30 + e10e32 * s21 / d_fwd;

    auto d_rev = 1.0 - e11p * s11 - e22p * s22 + e11p * e22p * delta;
    auto m22 = e33 + e23e32 * (s22 - e11p * delta) / d_rev;
    auto m12 = e03 + e23e01 * s12 / d_rev;
    return Sparam(m11, m12, m21, m22);
}

void testSOLT12TermNonIdealRoundTrip() {
    Calkit kit;
    kit.manufacturer = "TestKit";
    auto open = std::make_unique<OpenStandard>("Open", 50.0, 29.2, 2.2, 49.4, -310.0, 23.1, -0.15, 1001);
    auto shrt = std::make_unique<ShortStandard>("Short", 50.0, 31.8, 2.36, 2.07, -108.5, 2.17, -0.01, 1002);
    auto load = std::make_unique<LoadStandard>("Load", 50.0, 12.0, 0.5, 49.8, 12e-15, 0.2e-9, true, 1003);
    auto thru = std::make_unique<ThroughStandard>("Thru", 50.2, 47.5, 1.4, 1004);
    const auto *pOpen = open.get();
    const auto *pShort = shrt.get();
    const auto *pLoad = load.get();
    const auto *pThru = thru.get();
    kit.addStandard(std::move(open));
    kit.addStandard(std::move(shrt));
    kit.addStandard(std::move(load));
    kit.addStandard(std::move(thru));

    const size_t N = 51;
    std::vector<double> freqs(N);
    for (size_t i = 0; i < N; i++) {
        freqs[i] = 1e9 + 5e9 * static_cast<double>(i) / static_cast<double>(N - 1);
    }

    auto errTerms = [](double f) {
        double x = f / 6e9;
        struct E { Complex e00, e11, e10e01, e22, e10e32, e30, e33, e22p, e23e32, e11p, e23e01, e03; };
        return E{
            std::polar(0.05 + 0.02 * x, 1.2 * x),
            std::polar(0.08 + 0.03 * x, -0.9 * x),
            std::polar(0.85 - 0.10 * x, -2.5 * x),
            std::polar(0.07 + 0.01 * x, 0.6 * x),
            std::polar(0.75 - 0.12 * x, -3.1 * x),
            std::polar(0.002, 2.1 * x),
            std::polar(0.04 + 0.03 * x, -1.5 * x),
            std::polar(0.09 + 0.02 * x, 0.8 * x),
            std::polar(0.82 - 0.08 * x, -2.2 * x),
            std::polar(0.06 + 0.02 * x, -0.4 * x),
            std::polar(0.78 - 0.11 * x, -2.9 * x),
            std::polar(0.003, -1.7 * x),
        };
    };

    Calibration cal;
    cal.setCalkit(std::move(kit));
    cal.setDeviceSerial("TEST12345678");

    auto make1p = [](MeasType t, uint64_t sid, int64_t ts, unsigned int p) {
        CalMeasurement m;
        m.type = t; m.standard_id = sid; m.timestamp = ts; m.port = p;
        return m;
    };
    auto mO1 = make1p(MeasType::Open, 1001, 1700000000, 1);
    auto mS1 = make1p(MeasType::Short, 1002, 1700000001, 1);
    auto mL1 = make1p(MeasType::Load, 1003, 1700000002, 1);
    auto mO2 = make1p(MeasType::Open, 1001, 1700000003, 2);
    auto mS2 = make1p(MeasType::Short, 1002, 1700000004, 2);
    auto mL2 = make1p(MeasType::Load, 1003, 1700000005, 2);
    CalMeasurement mT;
    mT.type = MeasType::Through; mT.standard_id = 1004; mT.timestamp = 1700000006; mT.port1 = 1; mT.port2 = 2;
    CalMeasurement mIso;
    mIso.type = MeasType::Isolation; mIso.timestamp = 1700000007;

    for (double f : freqs) {
        auto e = errTerms(f);
        auto fwd1 = [&](Complex g) { return e.e00 + e.e10e01 * g / (1.0 - e.e11 * g); };
        auto fwd2 = [&](Complex g) { return e.e33 + e.e23e32 * g / (1.0 - e.e22p * g); };
        mO1.oneport_points.push_back({f, fwd1(pOpen->toS11(f))});
        mS1.oneport_points.push_back({f, fwd1(pShort->toS11(f))});
        mL1.oneport_points.push_back({f, fwd1(pLoad->toS11(f))});
        mO2.oneport_points.push_back({f, fwd2(pOpen->toS11(f))});
        mS2.oneport_points.push_back({f, fwd2(pShort->toS11(f))});
        mL2.oneport_points.push_back({f, fwd2(pLoad->toS11(f))});

        auto thMeas = forward12Term(pThru->toSparam(f), e.e00, e.e11, e.e10e01, e.e22, e.e10e32, e.e30,
                                    e.e33, e.e22p, e.e23e32, e.e11p, e.e23e01, e.e03);
        mT.twoport_points.emplace_back(f, thMeas);

        IsolationDatapoint isoDp;
        isoDp.frequency = f;
        isoDp.S = {{Complex(0.0), e.e03}, {e.e30, Complex(0.0)}};
        mIso.isolation_points.push_back(std::move(isoDp));
    }

    cal.setMeasurement(mO1);
    cal.setMeasurement(mS1);
    cal.setMeasurement(mL1);
    cal.setMeasurement(mO2);
    cal.setMeasurement(mS2);
    cal.setMeasurement(mL2);
    cal.setMeasurement(mT);
    cal.setMeasurement(mIso);
    cal.compute(CalType::SOLT, {1, 2});

    // Forward-simulate an asymmetric non-reciprocal 2-port DUT and verify recovery
    std::vector<Complex> s11(N), s21(N), s12(N), s22(N);
    std::vector<Sparam> expected;
    for (size_t i = 0; i < N; i++) {
        double f = freqs[i];
        double x = f / 6e9;
        Sparam dut(std::polar(0.32, -1.8 * x),
                   std::polar(0.41, -3.7 * x),
                   std::polar(0.68, -4.1 * x),
                   std::polar(0.25, 0.9 * x));
        expected.push_back(dut);
        auto e = errTerms(f);
        auto m = forward12Term(dut, e.e00, e.e11, e.e10e01, e.e22, e.e10e32, e.e30,
                               e.e33, e.e22p, e.e23e32, e.e11p, e.e23e01, e.e03);
        s11[i] = m.get(1, 1);
        s21[i] = m.get(2, 1);
        s12[i] = m.get(1, 2);
        s22[i] = m.get(2, 2);
    }

    cal.correctSweep2Port(freqs.data(), s11.data(), s21.data(), s12.data(), s22.data(), N);
    for (size_t i = 0; i < N; i++) {
        requireNear(s11[i], expected[i].get(1, 1), 1e-12, "SOLT S11");
        requireNear(s21[i], expected[i].get(2, 1), 1e-12, "SOLT S21");
        requireNear(s12[i], expected[i].get(1, 2), 1e-12, "SOLT S12");
        requireNear(s22[i], expected[i].get(2, 2), 1e-12, "SOLT S22");
    }

    // JSON round-trip check
    auto j = cal.toJSON();
    Calibration cal2;
    cal2.fromJSON(j);
    require(cal2.errorTerms().size() == cal.errorTerms().size(), "JSON roundtrip point count");
    for (size_t i = 0; i < cal.errorTerms().size(); i++) {
        requireNear(cal2.errorTerms()[i].D[0], cal.errorTerms()[i].D[0], 1e-14, "JSON roundtrip D[0]");
        requireNear(cal2.errorTerms()[i].T[0][1], cal.errorTerms()[i].T[0][1], 1e-14, "JSON roundtrip T[0][1]");
    }
    std::cout << "[PASS] testSOLT12TermNonIdealRoundTrip\n";
}

void testTRLRoundTrip() {
    Calkit kit;
    kit.addStandard(std::make_unique<ReflectStandard>("ShortReflect", true, 2001));
    kit.addStandard(std::make_unique<ThroughStandard>("ZeroThru", 50.0, 0.0, 0.0, 2002));
    // Line delay = 50 ps -> quarter-wave at 5 GHz, usable 1.11..8.89 GHz
    kit.addStandard(std::make_unique<LineStandard>("Line50ps", 50e-12, 50.0, 2003));

    const size_t N = 21;
    std::vector<double> freqs(N);
    for (size_t i = 0; i < N; i++) freqs[i] = 2e9 + 4e9 * static_cast<double>(i) / static_cast<double>(N - 1);

    // Build two arbitrary 2-port error boxes A (port 1) and B (port 2) in T-domain
    auto boxA = [](double f) {
        double x = f / 6e9;
        return Tparam(Sparam(std::polar(0.08, 0.4 * x), std::polar(0.9, -1.1 * x),
                             std::polar(0.88, -1.3 * x), std::polar(0.06, -0.7 * x)));
    };
    auto boxB = [](double f) {
        double x = f / 6e9;
        return Tparam(Sparam(std::polar(0.07, -0.5 * x), std::polar(0.87, -0.9 * x),
                             std::polar(0.91, -1.2 * x), std::polar(0.05, 0.8 * x)));
    };
    auto cascade = [&](double f, const Sparam &dut) {
        return Sparam(boxA(f) * Tparam(dut) * boxB(f));
    };

    Calibration cal;
    cal.setCalkit(std::move(kit));
    CalMeasurement mR1, mR2, mT, mL;
    mR1.type = MeasType::Reflect; mR1.standard_id = 2001; mR1.timestamp = 1; mR1.port = 1;
    mR2.type = MeasType::Reflect; mR2.standard_id = 2001; mR2.timestamp = 1; mR2.port = 2;
    mT.type = MeasType::Through; mT.standard_id = 2002; mT.timestamp = 1; mT.port1 = 1; mT.port2 = 2;
    mL.type = MeasType::Line; mL.standard_id = 2003; mL.timestamp = 1; mL.port1 = 1; mL.port2 = 2;

    for (double f : freqs) {
        Complex gamma_refl = std::polar(0.96, M_PI - 0.15 * (f / 6e9));  // imperfect short
        auto sA = Sparam(boxA(f));
        auto sB = Sparam(boxB(f));
        auto w1 = sA.get(1, 1) + sA.get(1, 2) * sA.get(2, 1) * gamma_refl / (1.0 - sA.get(2, 2) * gamma_refl);
        auto w2 = sB.get(2, 2) + sB.get(1, 2) * sB.get(2, 1) * gamma_refl / (1.0 - sB.get(1, 1) * gamma_refl);
        mR1.oneport_points.push_back({f, w1});
        mR2.oneport_points.push_back({f, w2});

        Sparam idealThru(0.0, 1.0, 1.0, 0.0);
        mT.twoport_points.emplace_back(f, cascade(f, idealThru));

        auto p = std::polar(1.0, -2.0 * M_PI * f * 50e-12);
        Sparam idealLine(0.0, p, p, 0.0);
        mL.twoport_points.emplace_back(f, cascade(f, idealLine));
    }

    cal.setMeasurement(mR1);
    cal.setMeasurement(mR2);
    cal.setMeasurement(mT);
    cal.setMeasurement(mL);
    cal.compute(CalType::TRL, {1, 2});

    std::vector<Complex> s11(N), s21(N), s12(N), s22(N);
    std::vector<Sparam> expected;
    for (size_t i = 0; i < N; i++) {
        double f = freqs[i];
        Sparam dut(Complex(0.2, -0.1), Complex(0.55, 0.25), Complex(0.55, 0.25), Complex(-0.15, 0.22));
        expected.push_back(dut);
        auto m = cascade(f, dut);
        s11[i] = m.get(1, 1);
        s21[i] = m.get(2, 1);
        s12[i] = m.get(1, 2);
        s22[i] = m.get(2, 2);
    }
    cal.correctSweep2Port(freqs.data(), s11.data(), s21.data(), s12.data(), s22.data(), N);
    for (size_t i = 0; i < N; i++) {
        requireNear(s11[i], expected[i].get(1, 1), 1e-11, "TRL S11");
        requireNear(s21[i], expected[i].get(2, 1), 1e-11, "TRL S21");
        requireNear(s12[i], expected[i].get(1, 2), 1e-11, "TRL S12");
        requireNear(s22[i], expected[i].get(2, 2), 1e-11, "TRL S22");
    }
    std::cout << "[PASS] testTRLRoundTrip\n";
}

void testSOLRUnknownThroughRoundTrip() {
    // Non-ideal Open/Short/Load standards + completely UNKNOWN reciprocal, lossy, mismatched,
    // asymmetric (~380 ps, ~-3.5 dB, S11 != S22) Through standard on a narrow high-frequency band (5.6..6.0 GHz).
    Calkit kit;
    kit.manufacturer = "TestKit";
    kit.addStandard(std::make_unique<OpenStandard>("Open", 50.0, 22.0, 0.4, 35.0, 0.0, 0.0, 0.0, 3001));
    kit.addStandard(std::make_unique<ShortStandard>("Short", 50.0, 18.0, 0.3, 12.0, 0.0, 0.0, 0.0, 3002));
    kit.addStandard(std::make_unique<LoadStandard>("Load", 50.0, 6.0, 0.1, 49.5, 40e-15, 0.0, true, 3003));
    // Notice: calkit's ThroughStandard is intentionally WRONG (0 ps ideal) so SOLR cannot cheat!
    kit.addStandard(std::make_unique<ThroughStandard>("IdealThru", 50.0, 0.0, 0.0, 3004));

    const auto *sOpen = kit.findById(3001);
    const auto *sShort = kit.findById(3002);
    const auto *sLoad = kit.findById(3003);

    const size_t N = 41;
    std::vector<double> freqs(N);
    for (size_t i = 0; i < N; i++) {
        freqs[i] = 5.6e9 + 0.4e9 * static_cast<double>(i) / static_cast<double>(N - 1);
    }

    // 8-term cascade error boxes A (port 1) and B (port 2) with substantial cable delay & asymmetry
    auto boxA = [](double f) {
        double x = (f - 5.6e9) / 0.4e9;
        return Tparam(Sparam(
            std::polar(0.09, -0.8 - 1.2 * x),
            std::polar(0.55, -2.0 * M_PI * f * 1.4e-9),
            std::polar(0.52, -2.0 * M_PI * f * 1.45e-9 + 0.3),
            std::polar(0.18, -0.9 - 2.1 * x)));
    };
    auto boxB = [](double f) {
        double x = (f - 5.6e9) / 0.4e9;
        return Tparam(Sparam(
            std::polar(0.22, -0.7 - 1.9 * x),
            std::polar(0.49, -2.0 * M_PI * f * 1.8e-9 - 0.4),
            std::polar(0.53, -2.0 * M_PI * f * 1.75e-9),
            std::polar(0.07, 0.6 - 1.1 * x)));
    };
    auto cascade = [&](double f, const Sparam &dut) {
        return Sparam(boxA(f) * Tparam(dut) * boxB(f));
    };

    // Unknown reciprocal through: ~380 ps delay, -3.5 dB loss, asymmetric mismatches S11 != S22
    auto unknownThru = [](double f) {
        double x = (f - 5.6e9) / 0.4e9;
        Complex s21 = std::polar(0.66 - 0.02 * x, -2.0 * M_PI * f * 380e-12 + 0.05 * x);
        Complex s11 = std::polar(0.14, 1.1 - 1.5 * x);
        Complex s22 = std::polar(0.09, -1.7 - 1.2 * x);
        return Sparam(s11, s21, s21, s22);
    };

    Calibration cal;
    cal.setCalkit(std::move(kit));
    CalMeasurement mO1, mS1, mL1, mO2, mS2, mL2, mT;
    mO1.type = MeasType::Open; mO1.port = 1; mO1.standard_id = 3001; mO1.timestamp = 1;
    mS1.type = MeasType::Short; mS1.port = 1; mS1.standard_id = 3002; mS1.timestamp = 1;
    mL1.type = MeasType::Load; mL1.port = 1; mL1.standard_id = 3003; mL1.timestamp = 1;
    mO2.type = MeasType::Open; mO2.port = 2; mO2.standard_id = 3001; mO2.timestamp = 1;
    mS2.type = MeasType::Short; mS2.port = 2; mS2.standard_id = 3002; mS2.timestamp = 1;
    mL2.type = MeasType::Load; mL2.port = 2; mL2.standard_id = 3003; mL2.timestamp = 1;
    mT.type = MeasType::Through; mT.port1 = 1; mT.port2 = 2; mT.standard_id = 3004; mT.timestamp = 1;

    for (double f : freqs) {
        auto sA = Sparam(boxA(f));
        auto sB = Sparam(boxB(f));
        auto measP1 = [&](Complex g) {
            return sA.get(1, 1) + sA.get(1, 2) * sA.get(2, 1) * g / (1.0 - sA.get(2, 2) * g);
        };
        auto measP2 = [&](Complex g) {
            return sB.get(2, 2) + sB.get(1, 2) * sB.get(2, 1) * g / (1.0 - sB.get(1, 1) * g);
        };
        mO1.oneport_points.push_back({f, measP1(sOpen->toS11(f))});
        mS1.oneport_points.push_back({f, measP1(sShort->toS11(f))});
        mL1.oneport_points.push_back({f, measP1(sLoad->toS11(f))});
        mO2.oneport_points.push_back({f, measP2(sOpen->toS11(f))});
        mS2.oneport_points.push_back({f, measP2(sShort->toS11(f))});
        mL2.oneport_points.push_back({f, measP2(sLoad->toS11(f))});
        mT.twoport_points.emplace_back(f, cascade(f, unknownThru(f)));
    }

    cal.setMeasurement(mO1);
    cal.setMeasurement(mS1);
    cal.setMeasurement(mL1);
    cal.setMeasurement(mO2);
    cal.setMeasurement(mS2);
    cal.setMeasurement(mL2);
    cal.setMeasurement(mT);

    // Compute SOLR with auto delay estimation (no user delay hint!)
    cal.compute(CalType::SOLR, {1, 2});
    require(cal.isActive() && cal.type() == CalType::SOLR, "SOLR must be active");
    auto info = cal.infoJSON();
    require(info.contains("solr") && info["solr"]["throughs"].size() == 1, "SOLR info metadata");
    double est_ps = info["solr"]["throughs"][0]["estimated_delay_ps"].get<double>();
    requireNearDouble(est_ps, 380.0, 25.0, "SOLR auto-estimated delay");

    // Verify SOLR recovers arbitrary non-reciprocal DUT to machine precision
    std::vector<Complex> s11(N), s21(N), s12(N), s22(N);
    std::vector<Sparam> expected;
    for (size_t i = 0; i < N; i++) {
        double f = freqs[i];
        double x = (f - 5.6e9) / 0.4e9;
        Sparam dut(
            Complex(0.24 - 0.05 * x, -0.18 + 0.04 * x),
            Complex(0.41, 0.22 - 0.08 * x),
            Complex(0.68, -0.19 + 0.06 * x),
            Complex(-0.14, 0.27 - 0.03 * x));
        expected.push_back(dut);
        auto m = cascade(f, dut);
        s11[i] = m.get(1, 1);
        s21[i] = m.get(2, 1);
        s12[i] = m.get(1, 2);
        s22[i] = m.get(2, 2);
    }
    auto s11_rt = s11, s21_rt = s21, s12_rt = s12, s22_rt = s22;
    cal.correctSweep2Port(freqs.data(), s11.data(), s21.data(), s12.data(), s22.data(), N);
    for (size_t i = 0; i < N; i++) {
        requireNear(s11[i], expected[i].get(1, 1), 1e-10, "SOLR S11");
        requireNear(s21[i], expected[i].get(2, 1), 1e-10, "SOLR S21");
        requireNear(s12[i], expected[i].get(1, 2), 1e-10, "SOLR S12");
        requireNear(s22[i], expected[i].get(2, 2), 1e-10, "SOLR S22");
    }

    // Verify format-3 JSON export produces standard LibreVNA-GUI SOLT with embedded Touchstone Through
    // and reloads with mathematically identical correction!
    auto exported = cal.toJSON();
    require(exported["format"] == 3 && exported["type"] == "SOLT", "SOLR exports as format-3 SOLT for LibreVNA-GUI");
    Calibration reloaded;
    reloaded.fromJSON(exported);
    require(reloaded.isActive() && reloaded.type() == CalType::SOLT, "Reloaded SOLR->SOLT active");
    reloaded.correctSweep2Port(freqs.data(), s11_rt.data(), s21_rt.data(), s12_rt.data(), s22_rt.data(), N);
    for (size_t i = 0; i < N; i++) {
        requireNear(s11_rt[i], expected[i].get(1, 1), 1e-10, "SOLR->SOLT reload S11");
        requireNear(s21_rt[i], expected[i].get(2, 1), 1e-10, "SOLR->SOLT reload S21");
        requireNear(s12_rt[i], expected[i].get(1, 2), 1e-10, "SOLR->SOLT reload S12");
        requireNear(s22_rt[i], expected[i].get(2, 2), 1e-10, "SOLR->SOLT reload S22");
    }

    // Verify flip_phase option cleanly inverts S21/S12 by 180 deg
    cal.setSolrOptions(0.0, true);
    cal.compute(CalType::SOLR, {1, 2});
    auto s11_f = s11, s21_f = s21, s12_f = s12, s22_f = s22;
    for (size_t i = 0; i < N; i++) {
        auto m = cascade(freqs[i], expected[i]);
        s11_f[i] = m.get(1, 1); s21_f[i] = m.get(2, 1); s12_f[i] = m.get(1, 2); s22_f[i] = m.get(2, 2);
    }
    cal.correctSweep2Port(freqs.data(), s11_f.data(), s21_f.data(), s12_f.data(), s22_f.data(), N);
    requireNear(s21_f[0], -expected[0].get(2, 1), 1e-10, "SOLR flip_phase S21");
    requireNear(s12_f[0], -expected[0].get(1, 2), 1e-10, "SOLR flip_phase S12");

    std::cout << "[PASS] testSOLRUnknownThroughRoundTrip (est_delay=" << est_ps << " ps)\n";
}

void testSampleCalFileSelfConsistency() {
    std::ifstream ifs("tests/fixtures/sample_solt_5_60G-6_00G_501pt.cal");
    if (!ifs) {
        ifs.open("../tests/fixtures/sample_solt_5_60G-6_00G_501pt.cal");
    }
    require(static_cast<bool>(ifs), "Could not open sample_solt_5_60G-6_00G_501pt.cal");
    std::ostringstream ss;
    ss << ifs.rdbuf();

    Calibration cal;
    cal.fromJSON(nlohmann::json::parse(ss.str()));
    require(cal.isActive(), "Sample cal must be active");
    require(cal.type() == CalType::SOLT, "Sample cal type must be SOLT");
    require(cal.ports() == std::vector<unsigned int>({1, 2}), "Sample cal ports must be [1, 2]");
    require(cal.deviceSerial() == "DEMO00000001", "Sample cal serial match");
    require(cal.errorTerms().size() == 501, "Sample cal must have 501 points");
    requireNearDouble(cal.minFreq(), 5.6e9, 1.0, "Sample cal minFreq");
    requireNearDouble(cal.maxFreq(), 6.0e9, 1.0, "Sample cal maxFreq");

    // Verify correcting the stored raw Through measurement recovers ideal [0, 1, 1, 0]!
    const CalMeasurement *thru = nullptr;
    const CalMeasurement *open1 = nullptr;
    const CalMeasurement *short2 = nullptr;
    const CalMeasurement *load1 = nullptr;
    for (const auto &m : cal.measurements()) {
        if (m.type == MeasType::Through) thru = &m;
        if (m.type == MeasType::Open && m.port == 1) open1 = &m;
        if (m.type == MeasType::Short && m.port == 2) short2 = &m;
        if (m.type == MeasType::Load && m.port == 1) load1 = &m;
    }
    require(thru && open1 && short2 && load1, "Expected measurements in sample cal");

    const size_t N = thru->twoport_points.size();
    std::vector<double> freqs(N);
    std::vector<Complex> s11(N), s21(N), s12(N), s22(N);
    for (size_t i = 0; i < N; i++) {
        freqs[i] = thru->twoport_points[i].frequency;
        s11[i] = thru->twoport_points[i].S.get(1, 1);
        s21[i] = thru->twoport_points[i].S.get(2, 1);
        s12[i] = thru->twoport_points[i].S.get(1, 2);
        s22[i] = thru->twoport_points[i].S.get(2, 2);
    }
    require(cal.getInterpolation(freqs.data(), N) == InterpolationType::Unchanged, "Exact grid status");

    cal.correctSweep2Port(freqs.data(), s11.data(), s21.data(), s12.data(), s22.data(), N);
    for (size_t i = 0; i < N; i++) {
        requireNear(s11[i], Complex(0.0, 0.0), 1e-12, "Sample cal Thru S11");
        requireNear(s21[i], Complex(1.0, 0.0), 1e-12, "Sample cal Thru S21");
        requireNear(s12[i], Complex(1.0, 0.0), 1e-12, "Sample cal Thru S12");
        requireNear(s22[i], Complex(0.0, 0.0), 1e-12, "Sample cal Thru S22");
    }

    // Verify Open P1, Load P1, Short P2
    for (size_t i = 0; i < N; i += 50) {
        std::map<std::string, Complex> m1{{"S11", open1->oneport_points[i].value}, {"S22", short2->oneport_points[i].value},
                                          {"S21", 0.0}, {"S12", 0.0}};
        cal.correctPoint(freqs[i], m1);
        requireNear(m1["S11"], Complex(1.0, 0.0), 1e-12, "Sample cal Open P1");
        requireNear(m1["S22"], Complex(-1.0, 0.0), 1e-12, "Sample cal Short P2");

        std::map<std::string, Complex> mL{{"S11", load1->oneport_points[i].value}, {"S22", 0.0}, {"S21", 0.0}, {"S12", 0.0}};
        cal.correctPoint(freqs[i], mL);
        requireNear(mL["S11"], Complex(0.0, 0.0), 1e-12, "Sample cal Load P1");
    }

    // Benchmark 4501-point sweep correction
    const size_t B = 4501;
    std::vector<double> bf(B);
    std::vector<Complex> b11(B, {0.2, 0.1}), b21(B, {0.5, -0.2}), b12(B, {0.5, -0.2}), b22(B, {-0.1, 0.2});
    for (size_t i = 0; i < B; i++) bf[i] = 5.6e9 + 0.4e9 * static_cast<double>(i) / static_cast<double>(B - 1);
    auto t0 = std::chrono::steady_clock::now();
    cal.correctSweep2Port(bf.data(), b11.data(), b21.data(), b12.data(), b22.data(), B);
    auto dt_us = std::chrono::duration_cast<std::chrono::microseconds>(std::chrono::steady_clock::now() - t0).count();
    std::cout << "[PASS] testSampleCalFileSelfConsistency (4501-pt 2-port SOLT + polar interp took " << dt_us << " us)\n";
}

void testDeembeddingAndTDR() {
    // Port extension autofit + apply
    const size_t N = 201;
    std::vector<double> freqs(N);
    std::vector<Complex> refl(N);
    double true_delay = 120e-12;
    double true_dc = 0.25;
    double true_loss = 0.6;
    double f_max = 6e9;
    for (size_t i = 0; i < N; i++) {
        freqs[i] = 1e8 + (f_max - 1e8) * static_cast<double>(i) / static_cast<double>(N - 1);
        double att_db = true_dc + true_loss * std::sqrt(freqs[i] / f_max);
        double att = std::pow(10.0, -att_db / 20.0);
        auto one_way = std::polar(att, -2.0 * M_PI * true_delay * freqs[i]);
        refl[i] = one_way * one_way;  // ideal open at end of extension
    }
    auto fit = autoFitPortExtension(freqs.data(), refl.data(), N);
    requireNearDouble(fit.delay_s, true_delay, 1e-14, "PortExt autofit delay");
    requireNearDouble(fit.dc_loss_db, true_dc, 1e-9, "PortExt autofit DC loss");
    requireNearDouble(fit.loss_db, true_loss, 1e-9, "PortExt autofit AC loss");

    PortExtensionConfig cfg{1, fit.delay_s, fit.dc_loss_db, fit.loss_db, fit.ref_freq_hz, 0.66};
    applyPortExtension2Port(cfg, freqs.data(), refl.data(), nullptr, nullptr, nullptr, N);
    for (size_t i = 0; i < N; i++) {
        requireNear(refl[i], Complex(1.0, 0.0), 1e-9, "PortExt de-embedded open");
    }

    // Impedance renormalization: 50 Ohm load -> S11 = -0.2 in 75 Ohm system
    Complex s11 = {0.0, 0.0}, s21 = {0.0, 0.0}, s12 = {0.0, 0.0}, s22 = {0.0, 0.0};
    renormalizeImpedance2Port(50.0, 75.0, &s11, &s21, &s12, &s22, 1);
    requireNear(s11, Complex(-0.2, 0.0), 1e-12, "Impedance renorm 50->75");
    renormalizeImpedance2Port(75.0, 50.0, &s11, &s21, &s12, &s22, 1);
    requireNear(s11, Complex(0.0, 0.0), 1e-12, "Impedance renorm 75->50");

    // Group delay of pure 2.5 ns line
    std::vector<Complex> s21_line(N);
    for (size_t i = 0; i < N; i++) {
        s21_line[i] = std::polar(1.0, -2.0 * M_PI * freqs[i] * 2.5e-9);
    }
    auto gd = computeGroupDelay(freqs.data(), s21_line.data(), N, 5);
    requireNearDouble(gd[N / 2], 2.5e-9, 1e-13, "GroupDelay 2.5ns");

    // TDR bandpass peak at 1.0 m cable (vf=0.66 -> round-trip tau = 2*1.0/(c*0.66))
    double tau = 2.0 * 1.0 / (299792458.0 * 0.66);
    std::vector<double> tf(201);
    std::vector<Complex> ts11(201);
    for (size_t i = 0; i < 201; i++) {
        tf[i] = 30e6 * static_cast<double>(i + 1);  // harmonic grid 30M..6.03G
        ts11[i] = std::polar(0.5, -2.0 * M_PI * tf[i] * tau);
    }
    TDRConfig tcfg;
    tcfg.mode = TDRMode::Bandpass;
    tcfg.window = WindowType::Hann;
    tcfg.velocity_factor = 0.66;
    auto tdr = computeTDR(tf.data(), ts11.data(), tf.size(), tcfg);
    size_t best_i = 0;
    double best_mag = -1.0;
    for (size_t i = 0; i < tdr.impulse.size(); i++) {
        if (tdr.distance_m[i] > 0.1 && std::abs(tdr.impulse[i]) > best_mag) {
            best_mag = std::abs(tdr.impulse[i]);
            best_i = i;
        }
    }
    requireNearDouble(tdr.distance_m[best_i], 1.0, 0.02, "TDR peak distance 1.0m");
    std::cout << "[PASS] testDeembeddingAndTDR\n";
}

void testCAPI() {
    auto *cal = lvna_cal_create();
    require(cal != nullptr, "lvna_cal_create");
    std::ifstream ifs("tests/fixtures/sample_solt_5_60G-6_00G_501pt.cal");
    if (!ifs) ifs.open("../tests/fixtures/sample_solt_5_60G-6_00G_501pt.cal");
    std::ostringstream ss;
    ss << ifs.rdbuf();
    require(lvna_cal_from_json(cal, ss.str().c_str()) == 0, std::string("lvna_cal_from_json: ") + lvna_last_error());
    char *info = lvna_cal_info_json(cal);
    require(info != nullptr, "lvna_cal_info_json");
    auto j = nlohmann::json::parse(info);
    lvna_free_string(info);
    require(j["points"] == 501 && j["type"] == "SOLT", "C API info JSON");
    lvna_cal_destroy(cal);
    std::cout << "[PASS] testCAPI\n";
}

}  // namespace

int main() {
    testSOLT12TermNonIdealRoundTrip();
    testTRLRoundTrip();
    testSOLRUnknownThroughRoundTrip();
    testSampleCalFileSelfConsistency();
    testDeembeddingAndTDR();
    testCAPI();
    std::cout << "ALL C++17 MATH TESTS PASSED\n";
    return 0;
}
