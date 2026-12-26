#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>
#include <optional>
#include <string>

namespace drill {
struct Section {
    std::string id, md5;
    int start, end, pass, drop;
    float initial, target, step;
    std::optional<int> max_gallops{}, max_doubles{};
    float min_acc = 0.f;
    bool hidden = true;
    int zone = 0;
};

enum class Result { Up, Repeat, Down, Cleared };
struct Progress {
    Result result;
    float speed;
};
inline Progress advance(const Section &s, float speed, int misses, int gallops, int doubles, float acc) {
    constexpr float tolerance = .001f, accuracyDrop = .02f;
    if(misses >= s.drop || (s.max_gallops && gallops > *s.max_gallops) ||
       (s.max_doubles && doubles > *s.max_doubles) || acc < std::nextafter(s.min_acc - accuracyDrop, 0.f))
        return {Result::Down, std::max(1.f, speed - s.step)};
    if(acc < s.min_acc) return {Result::Repeat, speed};
    if(misses <= s.pass) {
        if(speed + tolerance >= s.target) return {Result::Cleared, speed};
        return {Result::Up, std::min(s.target, speed + s.step)};
    }
    return {Result::Repeat, speed};
}

struct Point {
    float x, y;
    bool inside(Point center, float radius) const {
        const float dx = x - center.x, dy = y - center.y;
        return dx * dx + dy * dy <= radius * radius;
    }
};
struct Sample {
    int64_t ms;
    Point pos;
};
struct Tap : Sample {
    int mapTime;
    bool right;
};
struct Ghost {
    Point center, through, end;
    float radius;
    int early;
};

enum class Habit { None, Gallop, Double };
struct Attempt {
    static constexpr int historyMs = 120, earliest = 80, latest = 10;
    static constexpr int fastMs = 120, doubleMs = 20, run = 6;
    static constexpr double uneven = 1.20;
    static constexpr int episodeTaps = 32, episodeWindows = episodeTaps - run + 1;
    // A circle times out after its tap. Keep the lookback for taps still awaiting judgement.
    static constexpr int retainedMs = historyMs + 2 * fastMs;
    std::array<Sample, retainedMs> cursor{};
    std::array<Tap, 9> taps{};
    size_t samples{}, presses{};
    int left{}, early{}, gallops{}, gallopWindows{}, doubles{}, handStreak{};

    void sample(Sample s) {
        if(samples && cursor[(samples - 1) % cursor.size()].ms == s.ms) --samples;
        cursor[samples++ % cursor.size()] = s;
    }
    const Tap &previous(size_t n) const { return taps[(presses - 1 - n) % taps.size()]; }
    Habit press(Tap t) {
        taps[presses++ % taps.size()] = t;
        const int prior = handStreak;
        handStreak = 0;
        if(presses >= 2 && previous(1).right != t.right && t.ms - previous(1).ms < doubleMs) {
            ++doubles;
            return Habit::Double;
        }
        if(presses < run) return Habit::None;
        int64_t odd = 0, even = 0;
        for(int i = 0; i < run - 1; ++i) {
            const auto &a = previous(i), &b = previous(i + 1);
            const auto gap = a.ms - b.ms;
            if(a.right == b.right || gap >= fastMs || gap < doubleMs) return Habit::None;
            (i % 2 ? odd : even) += gap;
        }
        // Five gaps give three intervals on one hand, two on the other. Compare means.
        const double a = odd / 2., b = even / 3.;
        if(std::max(a, b) <= uneven * std::min(a, b)) return Habit::None;
        ++gallopWindows;
        // The even gaps end on the newest tap's hand. The sign tracks which hand is slower.
        const bool rightSlower = b > a ? t.right : !t.right;
        handStreak = rightSlower ? std::max(0, prior) + 1 : std::min(0, prior) - 1;
        if(std::abs(handStreak) == episodeWindows) {
            ++gallops;
            handStreak = 0;
        }
        return Habit::Gallop;
    }
    std::optional<Ghost> miss(int note, double window, Point center, float radius, Sample now) {
        double nearest = window;
        Sample reference = now;
        for(size_t i = 0; i < std::min(presses, taps.size()); ++i) {
            const auto &tap = previous(i);
            const double distance = std::abs(double(tap.mapTime) - note);
            if(distance <= nearest) {
                reference = tap;
                nearest = distance;
            }
        }
        if(reference.pos.inside(center, radius)) return {};
        for(size_t i = 0; i < std::min(samples, cursor.size()); ++i) {
            const auto &s = cursor[(samples - i - 1) % cursor.size()];
            const auto age = reference.ms - s.ms;
            if(age > earliest) break;
            if(age >= latest && s.pos.inside(center, radius)) {
                ++left;
                return Ghost{center, s.pos, reference.pos, radius, int(age)};
            }
        }
        return {};
    }
};
}  // namespace drill
