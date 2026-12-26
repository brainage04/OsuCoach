#include "../neomod-patch/Drill.h"
#include <cassert>
#include <cstdio>
#include <random>

using namespace drill;

int main(int argc, char **argv) {
    const Section section{"jump", "", 58000, 88000, 1, 4, 1.35f, 1.50f, .05f};
    const Section stamina{"stream", "", 0, 50000, 3, 10, 1.35f, 1.50f, .05f, 1, 1, .97f};
    const Section strict{"target", "", 0, 25000, 2, 6, 1.35f, 1.50f, .05f, 0, 0, .96f};
    if(argc > 1) {
        float speed = section.initial;
        for(char c : std::string(argv[1])) {
            auto progress = argc > 2
                ? advance(strict, speed, 0, c == 'g', c == 'd',
                          c == 'a' ? .93f : c == 'r' ? .95f : .96f)
                : advance(section, speed, c - '0', 0, 0, 1.f);
            if(progress.result == Result::Cleared) {
                std::puts("clear");
                break;
            }
            speed = progress.speed;
            std::printf("%.2f\n", double(speed));
        }
        return 0;
    }
    assert(advance(section, 1.49f, 1, 0, 0, 1.f).speed == section.target);
    assert(advance(section, 1.4995f, 0, 8, 8, .5f).result == Result::Cleared);
    assert(advance(section, 1.f, 4, 0, 0, 1.f).speed == 1.f);
    assert(advance(section, 1.35f, 3, 0, 0, 1.f).result == Result::Repeat);
    assert(advance(stamina, 1.35f, 3, 1, 1, .97f).result == Result::Up);
    assert(advance(stamina, 1.50f, 0, 2, 0, 1.f).result == Result::Down);
    assert(advance(stamina, 1.50f, 0, 0, 2, 1.f).result == Result::Down);
    assert(advance(stamina, 1.50f, 0, 0, 0, .95f).result == Result::Repeat);
    assert(advance(stamina, 1.50f, 0, 0, 0, .949f).result == Result::Down);
    assert(advance(stamina, 1.50f, 10, 0, 0, .96f).result == Result::Down);
    Attempt jitter;
    std::mt19937 rng(270);
    for(int i = 0; i < 330; ++i) {
        const int offset = int(rng() % 29) - 14;
        const int ms = int(std::round(i * 15000. / 270)) + offset;
        jitter.press({{ms, {0, 0}}, ms, bool(i % 2)});
    }
    assert(jitter.gallopWindows > 0);
    assert(advance(strict, 1.50f, 0, jitter.gallops, jitter.doubles, 1.f).result == Result::Cleared);
    Attempt uneven;
    for(int i = 0; i < 32; ++i) {
        const int ms = i * 56 + (i % 2) * 10;
        uneven.press({{ms, {0, 0}}, ms, bool(i % 2)});
    }
    assert(advance(strict, 1.50f, 0, uneven.gallops, uneven.doubles, 1.f).result == Result::Down);
    assert(advance(stamina, 1.35f, 0, uneven.gallops, uneven.doubles, 1.f).result == Result::Up);
    Attempt stream;
    auto play = [&](int first, int late) {
        for(int i = first; i < first + 20; ++i) {
            const int ms = i * 69 + (i == late ? 20 : 0);
            stream.press({{ms, {0, 0}}, ms, bool(i % 2)});
        }
        return advance(stamina, 1.35f, 0, stream.gallops, stream.doubles, 1.f).result;
    };
    assert(play(0, 8) == Result::Up);
    assert(stream.gallopWindows == 4);
    assert(advance(strict, 1.50f, 0, stream.gallops, 0, 1.f).result == Result::Cleared);
    assert(advance(strict, 1.50f, 0, 0, 1, 1.f).result == Result::Down);
    assert(play(20, 28) == Result::Up);
    for(int i = 32; i < 64; ++i) {
        const int ms = i * 56 + (i % 2) * 10;
        uneven.press({{ms, {0, 0}}, ms, bool(i % 2)});
    }
    assert(uneven.gallops == 2);
    assert(advance(stamina, 1.50f, 0, uneven.gallops, 0, 1.f).result == Result::Down);
    for(int i = 0; i < 32; ++i) {
        const int ms = 4000 + i * 56 - (i % 2) * 10;
        uneven.press({{ms, {0, 0}}, ms, bool(i % 2)});
    }
    assert(uneven.gallops == 3);
    assert(advance(stamina, 1.35f, 0, uneven.gallops, 0, 1.f).result == Result::Down);
    Attempt rhythm;
    auto tap = [&](int ms, bool right) { return rhythm.press({{ms, {0, 0}}, ms, right}); };
    assert(tap(0, false) == Habit::None);
    assert(tap(19, true) == Habit::Double);
    assert(tap(39, false) == Habit::None);
    assert(tap(40, false) == Habit::None);
    assert(rhythm.doubles == 1);
    for(int i = 0; i < 20; ++i) assert(tap(500 + i * 60, i % 2) == Habit::None);
    assert(tap(1760, false) == Habit::None);
    assert(tap(1820, true) == Habit::None);
    assert(tap(1910, false) == Habit::None);
    assert(tap(1970, true) == Habit::None);
    assert(tap(2060, false) == Habit::None);
    assert(tap(2120, true) == Habit::Gallop);
    assert(rhythm.gallopWindows == 1 && rhythm.gallops == 0);
    for(int age : {9, 10, 40, 80, 81}) {
        Attempt aim;
        for(int i = 0; i < 1000; ++i) aim.sample({i, {200, 200}});
        aim.sample({1000, {10, 0}});
        aim.press({{1000 + age, {20, 0}}, 1580, false});
        const auto ghost = aim.miss(1600, 100, {0, 0}, 10, {1100 + age, {90, 40}});
        assert(bool(ghost) == (age >= 10 && age <= 80));
        if(ghost) assert(ghost->early == age && ghost->end.x == 20 && ghost->through.x == 10);
        assert(aim.left == int(bool(ghost)));
    }
    Attempt still;
    still.sample({0, {0, 0}});
    assert(!still.miss(40, 100, {0, 0}, 10, {40, {0, 0}}));
    assert(still.miss(40, 100, {0, 0}, 10, {40, {50, 0}}));
}
