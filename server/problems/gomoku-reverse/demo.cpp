// A demo player in C++ for **reverse** renju: legal moves, chosen at random.
//
// The same skeleton as `demo.py`, in the language a C++ submission would
// start from. It exists so a player who wants to write in C++ has something
// that already speaks the protocol, rather than spending their first hour on
// stdin parsing.
//
// It is **not** a strategy sample: it does not look ahead and never checks
// whether its own move completes five -- which *loses* in this variant. A
// random player here is not merely weak; it will usually complete five by
// accident and lose to its own move. The demo is here to fill the ladder, not
// to demonstrate the game.
//
// Read `statement.md` for the protocol and the reverse rules.
//
// Build (the judge runs `g++ -O2 -std=c++17`):
//
//     g++ -O2 -std=c++17 -o demo demo.cpp
//     ./demo < some_input.txt
//
// The headers are listed one by one rather than `#include <bits/stdc++.h>`:
// that header is convenient but doubles the compile time, and compile time
// comes out of the player's own CPU budget.

#include <cstdio>
#include <cstring>
#include <random>
#include <vector>

namespace {

const int SIZE = 11;

// Read one line, without its newline. False at end of input.
bool read_line(char *buffer, int size) {
    if (std::fgets(buffer, size, stdin) == nullptr) return false;
    int length = static_cast<int>(std::strlen(buffer));
    while (length > 0 && (buffer[length - 1] == '\n' || buffer[length - 1] == '\r')) {
        buffer[--length] = '\0';
    }
    return true;
}

// One move, or false when there is nowhere left to play.
bool pick_move(std::mt19937 &rng, const bool taken[SIZE][SIZE], int *out_row, int *out_col) {
    std::vector<int> empty;
    empty.reserve(SIZE * SIZE);
    for (int r = 0; r < SIZE; ++r) {
        for (int c = 0; c < SIZE; ++c) {
            if (!taken[r][c]) empty.push_back(r * SIZE + c);
        }
    }
    if (empty.empty()) return false;
    std::uniform_int_distribution<std::size_t> pick(0, empty.size() - 1);
    const int square = empty[pick(rng)];
    *out_row = square / SIZE;
    *out_col = square % SIZE;
    return true;
}

}  // namespace

int main() {
    char line[256];

    // start <color> <seed>
    if (!read_line(line, sizeof line)) return 0;
    char colour[16] = {0};
    char seed[64] = {0};
    std::sscanf(line, "start %15s %63s", colour, seed);
    bool my_turn = std::strcmp(colour, "black") == 0;

    // The same seed produces the same game, so a replayed game looks the same.
    // This is C++'s own generator, not Python's: `demo.py` and this file will
    // not pick the same squares for one seed, and they are not supposed to --
    // each only has to be reproducible with itself.
    std::vector<unsigned int> seed_bytes(seed, seed + std::strlen(seed));
    std::seed_seq sequence(seed_bytes.begin(), seed_bytes.end());
    std::mt19937 rng(sequence);

    static bool taken[SIZE][SIZE];
    std::memset(taken, 0, sizeof taken);

    while (read_line(line, sizeof line)) {
        if (std::strncmp(line, "end", 3) == 0) return 0;

        char word[16] = {0};
        int row = -1;
        int col = -1;
        std::sscanf(line, "%15s %d %d", word, &row, &col);

        if (std::strcmp(word, "move") == 0) {
            // The opponent's move. `-1 -1` is the opening: nobody has played.
            if (row >= 0 && row < SIZE && col >= 0 && col < SIZE) {
                taken[row][col] = true;
            }
            my_turn = true;
        } else if (std::strcmp(word, "pass") == 0) {
            my_turn = true;
        }
        if (!my_turn) continue;

        if (pick_move(rng, taken, &row, &col)) {
            taken[row][col] = true;
            std::printf("move %d %d\n", row, col);
        } else {
            std::printf("pass\n");
        }
        // Without this the judge waits forever: stdout is block-buffered when
        // it is a pipe, so nothing reaches the reader until the buffer fills.
        std::fflush(stdout);
        my_turn = false;
    }
    return 0;
}