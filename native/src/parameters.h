// Extracted and adapted from jankae/LibreVNA (GPL-3.0)
// Original: Software/PC_Application/LibreVNA-GUI/Tools/parameters.h
#pragma once

#include <complex>
#include <stdexcept>
#include <string>
#include <vector>

#include <Eigen/Dense>
#include <nlohmann/json.hpp>

namespace librevna_math {

using Complex = std::complex<double>;

class Parameters {
public:
    Parameters(Complex m11);
    Parameters(Complex m11, Complex m12, Complex m21, Complex m22);
    explicit Parameters(int num_ports);
    Parameters() : Parameters(2) {}

    Eigen::MatrixXcd data;

    unsigned int ports() const { return static_cast<unsigned int>(data.cols()); }

    // 1-based indexing matching RF literature & LibreVNA
    Complex get(unsigned int row, unsigned int col) const { return data(row - 1, col - 1); }
    void set(unsigned int row, unsigned int col, Complex t) { data(row - 1, col - 1) = t; }

    nlohmann::json toJSON() const;
    void fromJSON(const nlohmann::json &j);
};

class Sparam;
class Zparam;
class Yparam;
class Tparam;
class ABCDparam;

class Sparam : public Parameters {
public:
    using Parameters::Parameters;
    explicit Sparam(const Tparam &t);
    Sparam(const ABCDparam &a, Complex Z01, Complex Z02);
    Sparam(const ABCDparam &a, Complex Z0);
    Sparam(const Zparam &Z, const std::vector<Complex> &Z0n);
    Sparam(const Zparam &Z, Complex Z0);

    Sparam operator+(const Sparam &r) const {
        Sparam p(static_cast<int>(ports()));
        p.data = data + r.data;
        return p;
    }
    Sparam operator*(const Complex &r) const {
        Sparam p(static_cast<int>(ports()));
        p.data = data * r;
        return p;
    }
    Sparam operator*(double r) const {
        Sparam p(static_cast<int>(ports()));
        p.data = data * r;
        return p;
    }
    void swapPorts(unsigned int p1, unsigned int p2);
    Sparam reduceTo(const std::vector<unsigned int> &ports) const;
};

class Zparam : public Parameters {
public:
    using Parameters::Parameters;
    explicit Zparam(int num_ports) : Parameters(num_ports) {}
    Zparam(const Sparam &S, const std::vector<Complex> &Z0n);
    Zparam(const Sparam &S, Complex Z0);
    explicit Zparam(const Yparam &Y);
};

class ABCDparam : public Parameters {
public:
    using Parameters::Parameters;
    ABCDparam() : Parameters(2) {}
    ABCDparam(const Sparam &s, Complex Z01, Complex Z02);
    ABCDparam(const Sparam &s, Complex Z0);

    ABCDparam operator*(const ABCDparam &r) const {
        ABCDparam p;
        p.data = data * r.data;
        return p;
    }
    ABCDparam inverse() const {
        ABCDparam inv;
        Complex det = data(0, 0) * data(1, 1) - data(0, 1) * data(1, 0);
        inv.data(0, 0) = data(1, 1) / det;
        inv.data(0, 1) = -data(0, 1) / det;
        inv.data(1, 0) = -data(1, 0) / det;
        inv.data(1, 1) = data(0, 0) / det;
        return inv;
    }
    ABCDparam operator*(const Complex &r) const {
        ABCDparam p;
        p.data = data * r;
        return p;
    }
    ABCDparam root() const {
        auto tau = data(0, 0) + data(1, 1);
        auto sigma = data(0, 0) * data(1, 1) - data(0, 1) * data(1, 0);
        auto s = std::sqrt(sigma);
        auto t = std::sqrt(tau + 2.0 * s);
        ABCDparam r = *this;
        r.data(0, 0) += s;
        r.data(1, 1) += s;
        r.data = r.data * (1.0 / t);
        return r;
    }
};

class Tparam : public Parameters {
public:
    using Parameters::Parameters;
    explicit Tparam(const Sparam &s);

    Tparam operator*(const Tparam &r) const {
        Tparam p;
        p.data = data * r.data;
        return p;
    }
    Tparam operator+(const Tparam &r) const {
        Tparam p;
        p.data = data + r.data;
        return p;
    }
    Tparam inverse() const {
        Tparam inv;
        Complex det = data(0, 0) * data(1, 1) - data(0, 1) * data(1, 0);
        inv.data(0, 0) = data(1, 1) / det;
        inv.data(0, 1) = -data(0, 1) / det;
        inv.data(1, 0) = -data(1, 0) / det;
        inv.data(1, 1) = data(0, 0) / det;
        return inv;
    }
    Tparam operator*(const Complex &r) const {
        Tparam p;
        p.data = data * r;
        return p;
    }
    Tparam operator*(double r) const {
        Tparam p;
        p.data = data * r;
        return p;
    }
    Tparam root() const {
        auto tau = data(0, 0) + data(1, 1);
        auto sigma = data(0, 0) * data(1, 1) - data(0, 1) * data(1, 0);
        auto s = std::sqrt(sigma);
        auto t = std::sqrt(tau + 2.0 * s);
        Tparam r = *this;
        r.data(0, 0) += s;
        r.data(1, 1) += s;
        r = r * (1.0 / t);
        return r;
    }
};

class Yparam : public Parameters {
public:
    using Parameters::Parameters;
    explicit Yparam(int num_ports) : Parameters(num_ports) {}
    Yparam(const Sparam &S, const std::vector<Complex> &Z0n);
    Yparam(const Sparam &S, Complex Z0);
    explicit Yparam(const Zparam &Z);
};

}  // namespace librevna_math
