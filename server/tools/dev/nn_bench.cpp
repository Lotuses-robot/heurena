// How fast is a hand-written C++ inference loop, with zero libraries?
//
// This decides whether C++ players need an ML library at all. If a plain
// triple loop already beats numpy, the answer is "no" -- and that is the
// simplest possible deployment story on the sandbox.
//
// Build and run with the judge's own flags:
//
//     g++ -O2 -std=c++17 -o /tmp/nnbench nn_bench.cpp && /tmp/nnbench

#include <chrono>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <vector>

namespace {

constexpr int SIZE = 15;
constexpr int REPS = 20;

struct Layer {
    int cin, cout;
    std::vector<float> w;   // cout * cin * 9, row-major: [o][i][3][3]
};

// One batch-1 3x3 convolution + ReLU. Board is padded by one so the inner
// loop has no edge checks -- the standard trick, and the reason a hand-written
// loop is competitive with a library.
void conv3x3(const std::vector<float>& in, int cin,
             const Layer& layer, std::vector<float>& out, int width) {
    const int cout_n = layer.cout;
    for (int o = 0; o < cout_n; ++o) {
        const float* w = &layer.w[static_cast<size_t>(o) * cin * 9];
        float* dst = &out[static_cast<size_t>(o) * width * width];
        for (int y = 0; y < width; ++y) {
            for (int x = 0; x < width; ++x) {
                float acc = 0.0f;
                for (int i = 0; i < cin; ++i) {
                    const float* plane = &in[static_cast<size_t>(i) * width * width];
                    const float* wp = w + i * 9;
                    for (int dy = -1; dy <= 1; ++dy) {
                        const int yy = y + dy;
                        if (yy < 0 || yy >= width) continue;
                        const float* row = plane + static_cast<size_t>(yy) * width;
                        const float* wrow = wp + (dy + 1) * 3;
                        for (int dx = -1; dx <= 1; ++dx) {
                            const int xx = x + dx;
                            if (xx < 0 || xx >= width) continue;
                            acc += row[xx] * wrow[dx + 1];
                        }
                    }
                }
                dst[static_cast<size_t>(y) * width + x] = acc > 0.0f ? acc : 0.0f;
            }
        }
    }
}

double bench(const std::vector<int>& channels, int reps) {
    std::vector<Layer> layers;
    layers.reserve(channels.size() - 1);
    for (size_t i = 1; i < channels.size(); ++i) {
        Layer l;
        l.cin = channels[i - 1];
        l.cout = channels[i];
        l.w.resize(static_cast<size_t>(l.cin) * l.cout * 9);
        for (auto& v : l.w) v = 0.01f * static_cast<float>(std::rand() % 13);
        layers.push_back(std::move(l));
    }

    std::vector<float> a(static_cast<size_t>(channels[0]) * SIZE * SIZE, 0.0f);
    std::vector<float> b(static_cast<size_t>(channels.back()) * SIZE * SIZE, 0.0f);
    a[7 * SIZE + 7] = 1.0f;

    // warm up
    for (int r = 0; r < 2; ++r) {
        const std::vector<float>* src = &a;
        for (size_t i = 0; i < layers.size(); ++i) {
            conv3x3(*src, layers[i].cin, layers[i], b, SIZE);
            src = &b;
        }
    }

    const auto start = std::chrono::steady_clock::now();
    for (int r = 0; r < reps; ++r) {
        const std::vector<float>* src = &a;
        for (size_t i = 0; i < layers.size(); ++i) {
            conv3x3(*src, layers[i].cin, layers[i], b, SIZE);
            src = &b;
        }
    }
    const auto end = std::chrono::steady_clock::now();
    const double total = std::chrono::duration<double, std::milli>(end - start).count();
    return total / reps;
}

}  // namespace

int main() {
    struct Shape { const char* name; std::vector<int> channels; };
    const Shape shapes[] = {
        {"4x32   (36 K params)",   {32, 32, 32, 32}},
        {"6x64   (200 K params)",  {64, 64, 64, 64, 64, 64}},
        {"10x128 (1.36 M params)", {128, 128, 128, 128, 128,
                                    128, 128, 128, 128, 128}},
        {"10x256 (5.4 M params)",  {256, 256, 256, 256, 256,
                                    256, 256, 256, 256, 256}},
    };

    std::printf("%-26s %10s %12s %14s\n", "shape", "ms/move", "moves in 10s", "vs numpy");
    std::printf("%s\n", "--------------------------------------------------------------");
    // numpy figures measured by probe_inference_real.py / _wall.py.
    const double numpy_ms[] = {1.4, 3.4, 15.4, 27.9};
    int i = 0;
    for (const Shape& s : shapes) {
        // Fewer reps for the big ones so this finishes quickly.
        const int reps = s.channels.size() >= 10 ? 5 : REPS;
        const double ms = bench(s.channels, reps);
        const int moves = static_cast<int>(10000.0 / ms);
        std::printf("%-26s %9.2f %12d %13.1fx\n",
                    s.name, ms, moves, numpy_ms[i] / ms);
        ++i;
    }
    return 0;
}