"""Build configuration compiling the extracted Qt-free LibreVNA C++17 math library."""
from setuptools import Extension, setup

MATH_SOURCES = [
    "native/src/fftcomplex.cpp",
    "native/src/util.cpp",
    "native/src/parameters.cpp",
    "native/src/touchstone.cpp",
    "native/src/calkit.cpp",
    "native/src/calibration.cpp",
    "native/src/deembedding.cpp",
    "native/src/tdr.cpp",
    "native/src/c_api.cpp",
]

math_ext = Extension(
    "librevnactl._librevna_math",
    sources=MATH_SOURCES,
    include_dirs=["native/include", "native/src", "native/third_party"],
    extra_compile_args=["-O3", "-std=c++17", "-fvisibility=hidden"],
    language="c++",
)

setup(ext_modules=[math_ext])
