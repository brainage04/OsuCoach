#include "../neomod-patch/Drill.h"
#include <cassert>
#include <cstdio>

using namespace drill;

int main(int argc, char **argv) {
    const Section section{"jump", "", 58000, 88000, 1, 4, 1.35f, 1.50f, .05f};
    if(argc > 1) {
        float speed = section.initial;
        for(char c : std::string(argv[1])) {
            auto progress = advance(section, speed, c - '0');
            if(progress.result == Result::Cleared) {
                std::puts("clear");
                break;
            }
            speed = progress.speed;
            std::printf("%.2f\n", double(speed));
        }
        return 0;
    }
    assert(advance(section, 1.49f, 1).speed == section.target);
    assert(advance(section, 1.4995f, 0).result == Result::Cleared);
    assert(advance(section, 1.f, 4).speed == 1.f);
    assert(advance(section, 1.35f, 3).result == Result::Repeat);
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
    assert(rhythm.gallops == 1);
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
