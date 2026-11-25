// Just above the `<bits>` case: the header set a contestant writing numerical
// code actually includes, without requiring Eigen on the sandbox host.
//
// The point is compile pressure: many templates, many translation units'
// worth of declarations, and a real optimiser workload. This is the shape
// that matters, not the specific header.

#include <bits/stdc++.h>
using namespace std;

template <typename T>
struct Matrix {
    vector<T> data;
    int rows, cols;
    Matrix(int r, int c) : data(size_t(r) * c), rows(r), cols(c) {}
    T &at(int r, int c) { return data[size_t(r) * cols + c]; }
    const T &at(int r, int c) const { return data[size_t(r) * cols + c]; }
};

template <typename T>
Matrix<T> multiply(const Matrix<T> &a, const Matrix<T> &b) {
    Matrix<T> out(a.rows, b.cols);
    for (int i = 0; i < a.rows; ++i)
        for (int k = 0; k < a.cols; ++k) {
            const T aik = a.at(i, k);
            for (int j = 0; j < b.cols; ++j) out.at(i, j) += aik * b.at(k, j);
        }
    return out;
}

template <typename T>
Matrix<T> transpose(const Matrix<T> &a) {
    Matrix<T> out(a.cols, a.rows);
    for (int i = 0; i < a.rows; ++i)
        for (int j = 0; j < a.cols; ++j) out.at(j, i) = a.at(i, j);
    return out;
}

// Instantiating across several types is what makes the compiler work.
template <typename T>
T sum_all(const Matrix<T> &m) {
    T acc = T();
    for (const auto &v : m.data) acc += v;
    return acc;
}

int main() {
    Matrix<float> a(64, 64), b(64, 64);
    for (int i = 0; i < 64; ++i)
        for (int j = 0; j < 64; ++j) {
            a.at(i, j) = float((i * 31 + j * 17) % 100) / 100.0f;
            b.at(i, j) = float((i * 13 + j * 29) % 100) / 100.0f;
        }

    auto c = multiply(a, transpose(b));
    auto d = multiply(c, a);
    double total = double(sum_all(c)) + double(sum_all(d));

    // --- protocol ---
    char line[128];
    if (!fgets(line, sizeof line, stdin)) return 0;

    bool mine = false;
    if (strncmp(line, "start", 5) == 0) {
        char colour[16] = {0};
        sscanf(line, "start %15s", colour);
        mine = strcmp(colour, "black") == 0;
    }

    static bool taken[15][15];
    while (fgets(line, sizeof line, stdin)) {
        if (strncmp(line, "end", 3) == 0) return 0;
        if (strncmp(line, "move", 4) == 0) {
            int r, c2;
            if (sscanf(line, "move %d %d", &r, &c2) == 2
                && r >= 0 && r < 15 && c2 >= 0 && c2 < 15) {
                taken[r][c2] = true;
            }
            mine = true;
        }
        if (!mine) continue;

        for (int r = 0; r < 15; ++r)
            for (int c2 = 0; c2 < 15; ++c2)
                if (!taken[r][c2]) {
                    taken[r][c2] = true;
                    printf("move %d %d\n", r, c2);
                    fflush(stdout);
                    goto next_round;
                }
        printf("pass\n");
        fflush(stdout);
    next_round:
        (void)total;
    }
    return 0;
}