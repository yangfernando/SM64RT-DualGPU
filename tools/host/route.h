// Linked into host_route.exe only. Never drive the user's keyboard or save.
#include <stdlib.h>
extern s16 gCurrLevelNum;
static unsigned route_age, route_tick;
static int route_level;

int route_destination(void) {
    static int target = -1;
    if (target < 0) {
        const char *name = getenv("HOST_SCENE");
        target = !name ? 0 : *name == 'b' ? LEVEL_BOB :
                 *name == 'j' ? LEVEL_JRB : LEVEL_CASTLE;
    }
    return target;
}

static void route_pad(void) {
    ++route_tick;
    if (route_level != gCurrLevelNum) {
        route_level = gCurrLevelNum;
        route_age = 0;
    }
    ++route_age;
    OSContPad *pad = gControllers[0].controllerData;
    if (!pad) return;
    pad->stick_x = pad->stick_y = 0;
    pad->button = 0;
    if (route_destination() && route_level == route_destination()) {
        // Sweep the camera around spawn. Avoid uncontrolled traversal, deaths
        // and save prompts. A also confirms the initial star selection.
        if (route_age % 90 == 12) pad->button = A_BUTTON;
        if (route_age % 120 == 60) pad->button = R_CBUTTONS;
    } else if (route_level != LEVEL_CASTLE_GROUNDS && route_level != LEVEL_CASTLE && route_level != LEVEL_CASTLE_COURTYARD) {
        if (route_tick % 20 == 0) pad->button = (route_tick % 40) ? START_BUTTON : A_BUTTON;
    } else if (route_age > 65) {
        pad->stick_y = route_age < 120 ? 65 : 0;
        pad->stick_x = (route_age / 36) % 2 ? 55 : -55;
        if (route_age % 38 < 6) pad->button = A_BUTTON;
    }
}

int route_warp(void) {
    if (route_destination()) return route_level == LEVEL_CASTLE_GROUNDS && route_age > 90;
    return route_age > 215 && (route_level == LEVEL_CASTLE || route_level == LEVEL_CASTLE_GROUNDS ||
                               route_level == LEVEL_CASTLE_COURTYARD);
}
