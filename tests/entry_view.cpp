#include "../tools/host/entry_view.h"
#include <cassert>
#include <limits>

int main() {
    int a, b;
    EntryView first{&a, 656, 0, 26, 1, false, .78f, 1.f, 1000.f};
    for (int i=0; i<4; ++i) first.matrix[i][i] = 1.f;
    auto next = first;
    next.sub = 2;  // subframe 1 skipped
    assert(next.follows(first));
    assert(!first.follows(first));
    assert(!first.follows(next));
    auto changed = first;
    changed.view = &b;
    assert(!next.follows(changed));
    changed = first;
    changed.tick--;
    assert(!next.follows(changed));
    changed = first;
    changed.level++;
    assert(!next.follows(changed));
    changed = first;
    changed.area++;
    assert(!next.follows(changed));
    changed = first;
    changed.demo = true;
    assert(!next.follows(changed));
    changed = first;
    changed.fov += .001f;
    assert(!next.follows(changed));
    changed = first;
    changed.nearZ = .5f;
    assert(!next.follows(changed));
    changed = first;
    changed.farZ += 1.f;
    assert(!next.follows(changed));
    changed = first;
    changed.matrix[3][2] = .00001f;
    assert(!next.follows(changed));
    next.matrix[3][2] = changed.matrix[3][2] = std::numeric_limits<float>::infinity();
    assert(!next.follows(changed));
}
