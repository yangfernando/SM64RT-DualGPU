# Additional target. Keep the upstream EXE, object files and resources intact.
PROBE := $(BUILD_DIR)/$(NAME).o
PROBE_INPUT := $(BUILD_DIR)/$(NAME).cpp
PROBE_OBJECTS := $(subst $(BUILD_DIR)/src/pc/gfx/gfx_rt64.o,$(PROBE),$(O_FILES))
ifeq ($(NAME),host_live)
PROBE_OBJECTS := $(subst $(BUILD_DIR)/src/pc/fs/fs.o,$(BUILD_DIR)/live_fs.o,$(PROBE_OBJECTS))
$(BUILD_DIR)/live_fs.o: $(BUILD_DIR)/live_fs.c
	$(CC) -c $(CFLAGS) -iquote src/pc/fs -o $@ $<
endif
ifneq ($(filter host_bridge host_capture,$(NAME)),)
PROBE_OBJECTS := $(subst $(BUILD_DIR)/src/menu/level_select_menu.o,$(BUILD_DIR)/host_menu.o,$(PROBE_OBJECTS))
$(BUILD_DIR)/host_menu.o: $(BUILD_DIR)/host_menu.c
	$(CC) -c $(CFLAGS) -iquote src/menu -o $@ $<
endif
$(PROBE): $(PROBE_INPUT)
	$(CXX) -c $(CFLAGS) -iquote src/pc/gfx -iquote ../../tools/host -o $@ $<

$(BUILD_DIR)/$(NAME).exe: $(PROBE_OBJECTS) $(SOUND_OBJ_FILES) $(ULTRA_O_FILES) $(GODDARD_O_FILES)
	$(LD) -L $(BUILD_DIR) -o $@ $^ $(LDFLAGS)

ifeq ($(NAME),host_live)
ROUTE_OBJECTS := $(subst $(BUILD_DIR)/src/game/game_init.o,$(BUILD_DIR)/route_pad.o,$(PROBE_OBJECTS))
ROUTE_OBJECTS := $(subst $(BUILD_DIR)/src/game/level_update.o,$(BUILD_DIR)/route_level.o,$(ROUTE_OBJECTS))
$(BUILD_DIR)/route_%.o: $(BUILD_DIR)/route_%.c
	$(CC) -c $(CFLAGS) -iquote src/game -iquote ../../tools/host -o $@ $<
$(BUILD_DIR)/host_route.exe: $(ROUTE_OBJECTS) $(SOUND_OBJ_FILES) $(ULTRA_O_FILES) $(GODDARD_O_FILES)
	$(LD) -L $(BUILD_DIR) -o $@ $^ $(LDFLAGS)
endif
