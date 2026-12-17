// Extracted and adapted from jankae/LibreVNA (GPL-3.0)
// Original: Software/PC_Application/LibreVNA-GUI/Tools/parameters.cpp
#include "parameters.h"

namespace librevna_math {

using std::conj;
using std::real;
using std::sqrt;

Sparam::Sparam(const Tparam &t) {
    data = Eigen::MatrixXcd(2, 2);
    set(1, 1, t.get(1, 2) / t.get(2, 2));
    set(2, 1, Complex(1.0) / t.get(2, 2));
    set(1, 2, (t.get(1, 1) * t.get(2, 2) - t.get(1, 2) * t.get(2, 1)) / t.get(2, 2));
    set(2, 2, -t.get(2, 1) / t.get(2, 2));
}

Sparam::Sparam(const ABCDparam &a, Complex Z01, Complex Z02) {
    data = Eigen::MatrixXcd(2, 2);
    auto denom = a.get(1, 1) * Z02 + a.get(1, 2) + a.get(2, 1) * Z01 * Z02 + a.get(2, 2) * Z01;
    set(1, 1, (a.get(1, 1) * Z02 + a.get(1, 2) - a.get(2, 1) * conj(Z01) * Z02 - a.get(2, 2) * conj(Z01)) / denom);
    set(1, 2, (2.0 * (a.get(1, 1) * a.get(2, 2) - a.get(1, 2) * a.get(2, 1)) * sqrt(real(Z01) * real(Z02))) / denom);
    set(2, 1, (2.0 * sqrt(real(Z01) * real(Z02))) / denom);
    set(2, 2, (-a.get(1, 1) * conj(Z02) + a.get(1, 2) - a.get(2, 1) * Z01 * conj(Z02) + a.get(2, 2) * Z01) / denom);
}

Sparam::Sparam(const ABCDparam &a, Complex Z0) : Sparam(a, Z0, Z0) {}

Sparam::Sparam(const Zparam &Z, const std::vector<Complex> &Z0n) {
    if (Z.ports() != Z0n.size()) {
        throw std::runtime_error("number of supplied characteristic impedances does not match number of ports");
    }
    auto ident = Eigen::MatrixXcd::Identity(Z.ports(), Z.ports());
    Eigen::MatrixXcd sqrty = Eigen::MatrixXcd::Zero(Z.ports(), Z.ports());
    for (unsigned int i = 0; i < Z.ports(); i++) {
        sqrty(i, i) = 1.0 / sqrt(Z0n[i]);
    }
    auto yZy = sqrty * Z.data * sqrty;
    data = (yZy - ident) * (yZy + ident).inverse();
}

Sparam::Sparam(const Zparam &Z, Complex Z0) : Sparam(Z, std::vector<Complex>(Z.ports(), Z0)) {}

void Sparam::swapPorts(unsigned int p1, unsigned int p2) {
    data.col(p1 - 1).swap(data.col(p2 - 1));
    data.row(p1 - 1).swap(data.row(p2 - 1));
}

Sparam Sparam::reduceTo(const std::vector<unsigned int> &target_ports) const {
    Sparam ret(static_cast<int>(target_ports.size()));
    for (unsigned int from = 0; from < target_ports.size(); from++) {
        for (unsigned int to = 0; to < target_ports.size(); to++) {
            ret.data(to, from) = get(target_ports[to], target_ports[from]);
        }
    }
    return ret;
}

ABCDparam::ABCDparam(const Sparam &s, Complex Z01, Complex Z02) {
    if (s.ports() != 2) {
        throw std::runtime_error("Can only create ABCD parameter from 2 port S parameters");
    }
    data = Eigen::MatrixXcd(2, 2);
    auto denom = 2.0 * s.get(2, 1) * sqrt(real(Z01) * real(Z02));
    set(1, 1, ((conj(Z01) + s.get(1, 1) * Z01) * (1.0 - s.get(2, 2)) + s.get(1, 2) * s.get(2, 1) * Z01) / denom);
    set(1, 2, ((conj(Z01) + s.get(1, 1) * Z01) * (conj(Z02) + s.get(2, 2) * Z02) - s.get(1, 2) * s.get(2, 1) * Z01 * Z02) / denom);
    set(2, 1, ((1.0 - s.get(1, 1)) * (1.0 - s.get(2, 2)) - s.get(1, 2) * s.get(2, 1)) / denom);
    set(2, 2, ((1.0 - s.get(1, 1)) * (conj(Z02) + s.get(2, 2) * Z02) + s.get(1, 2) * s.get(2, 1) * Z02) / denom);
}

ABCDparam::ABCDparam(const Sparam &s, Complex Z0) : ABCDparam(s, Z0, Z0) {}

Tparam::Tparam(const Sparam &s) {
    if (s.ports() != 2) {
        throw std::runtime_error("Can only create T parameter from 2 port S parameters");
    }
    data = Eigen::MatrixXcd(2, 2);
    set(1, 1, -(s.get(1, 1) * s.get(2, 2) - s.get(1, 2) * s.get(2, 1)) / s.get(2, 1));
    set(1, 2, s.get(1, 1) / s.get(2, 1));
    set(2, 1, -s.get(2, 2) / s.get(2, 1));
    set(2, 2, 1.0 / s.get(2, 1));
}

Parameters::Parameters(Complex m11) : Parameters(1) {
    data(0, 0) = m11;
}

Parameters::Parameters(Complex m11, Complex m12, Complex m21, Complex m22) : Parameters(2) {
    data(0, 0) = m11;
    data(0, 1) = m12;
    data(1, 0) = m21;
    data(1, 1) = m22;
}

Parameters::Parameters(int num_ports) {
    data = Eigen::MatrixXcd::Zero(num_ports, num_ports);
}

nlohmann::json Parameters::toJSON() const {
    nlohmann::json ret;
    for (unsigned int i = 0; i < ports(); i++) {
        for (unsigned int j = 0; j < ports(); j++) {
            std::string prefix = "m" + std::to_string(i + 1) + std::to_string(j + 1);
            ret[prefix + "_real"] = data(i, j).real();
            ret[prefix + "_imag"] = data(i, j).imag();
        }
    }
    return ret;
}

void Parameters::fromJSON(const nlohmann::json &j) {
    unsigned int max_port = 0;
    for (const auto &item : j.items()) {
        const auto &key = item.key();
        if (key.size() >= 3 && key[0] == 'm' && std::isdigit(static_cast<unsigned char>(key[1]))
            && std::isdigit(static_cast<unsigned char>(key[2]))) {
            unsigned int r = static_cast<unsigned int>(key[1] - '0');
            unsigned int c = static_cast<unsigned int>(key[2] - '0');
            if (r > max_port) max_port = r;
            if (c > max_port) max_port = c;
        }
    }
    data = Eigen::MatrixXcd::Zero(max_port, max_port);
    for (unsigned int i = 0; i < max_port; i++) {
        for (unsigned int col = 0; col < max_port; col++) {
            std::string prefix = "m" + std::to_string(i + 1) + std::to_string(col + 1);
            if (j.contains(prefix + "_real") && j.contains(prefix + "_imag")) {
                data(i, col) = Complex(j.value(prefix + "_real", 0.0), j.value(prefix + "_imag", 0.0));
            }
        }
    }
}

Yparam::Yparam(const Sparam &S, const std::vector<Complex> &Z0n) : Yparam(Zparam(S, Z0n)) {}
Yparam::Yparam(const Sparam &S, Complex Z0) : Yparam(Zparam(S, Z0)) {}
Yparam::Yparam(const Zparam &Z) { data = Z.data.inverse(); }

Zparam::Zparam(const Sparam &S, const std::vector<Complex> &Z0n) {
    if (S.ports() != Z0n.size()) {
        throw std::runtime_error("number of supplied characteristic impedances does not match number of ports");
    }
    auto ident = Eigen::MatrixXcd::Identity(S.ports(), S.ports());
    Eigen::MatrixXcd sqrtz = Eigen::MatrixXcd::Zero(S.ports(), S.ports());
    for (unsigned int i = 0; i < S.ports(); i++) {
        sqrtz(i, i) = sqrt(Z0n[i]);
    }
    data = sqrtz * (ident + S.data) * (ident - S.data).inverse() * sqrtz;
}

Zparam::Zparam(const Sparam &S, Complex Z0) : Zparam(S, std::vector<Complex>(S.ports(), Z0)) {}
Zparam::Zparam(const Yparam &Y) { data = Y.data.inverse(); }

}  // namespace librevna_math
