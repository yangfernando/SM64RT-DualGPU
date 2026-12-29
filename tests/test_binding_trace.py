import csv
from pathlib import Path
import tempfile
import unittest

from tools.host import binding_trace
from tools.host.check_live import RESOURCE_HEADER


HEADER = ('event', 'id', 'a', 'b', 'c', 'd', 'e')
DEVICE_FIELDS = ('key', 'instances', 'unique_blas')


def event(kind, generation, *values):
    return (kind, generation, *values, *([0] * (5-len(values))))


def resources(key, *, meshes, instances, writes, rebinds):
    row = dict.fromkeys(RESOURCE_HEADER, 0)
    row.update(key=key, bindings=instances[0]-instances[1], lights=2,
               mesh_writes=writes[0], instance_writes=writes[1], rebinds=rebinds,
               light_updates=key//8-9)
    for kind, (created, dropped) in (
            ('mesh', meshes), ('instance', instances), ('scene', (1, 0)),
            ('view', (1, 0)), ('shader', (1, 0)), ('texture', (1, 0))):
        row.update({f'{kind}_created':created, f'{kind}_dropped':dropped, f'{kind}_live':created-dropped})
    return row


class BindingTrace(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.rows = [dict(key=str(key), tick=str(tick), level='16', area='1', lights='2',
                          static='2', dynamic='1', frame=str(i))
                     for i, (key, tick) in enumerate([(0,9), (80,10), (88,11), (96,12)])]
        self.events = [
            event('mesh',10,100,200,1), event('mesh',11,101,201,1), event('mesh',12,102,202,0),
            event('upload',10), event('upload',11), event('upload',12),
            event('instance',20,120,220), event('instance',21,121,221), event('instance',22,122,222),
            event('bind',20,10,1), event('bind',21,10,1), event('bind',22,12,1), event('draw',80),
            # One changes material, another moves to a different RT mesh. A
            # new raster instance reuses both addresses of the retired one.
            event('bind',20,10,1,2), event('bind',21,11,1), event('drop_instance',22),
            event('instance',23,122,222), event('bind',23,12,1), event('draw',88),
            # Reuse mesh and instance addresses again, this time for an RT
            # mesh. The continuing instance 20 sees a new upload to mesh 10.
            event('drop_instance',23), event('drop_mesh',12), event('mesh',30,102,202,1),
            event('upload',30), event('upload',10), event('instance',31,122,222),
            event('bind',20,10,1,2), event('bind',21,11,1), event('bind',31,30,1), event('draw',96),
        ]
        self.resources = [
            resources(80, meshes=(3,0), instances=(3,0), writes=(3,3), rebinds=0),
            resources(88, meshes=(3,0), instances=(4,1), writes=(3,6), rebinds=2),
            resources(96, meshes=(4,1), instances=(5,2), writes=(5,9), rebinds=2),
        ]
        self.devices = [(7,1,1), (7,1,1), (80,2,1), (88,2,2), (96,3,3)]

    def inspect(self, *, events=None, snapshots=None, devices=None, rows=None):
        with (self.folder/'bindings.csv').open('w',newline='') as file:
            writer = csv.writer(file)
            writer.writerow(HEADER)
            writer.writerows(self.events if events is None else events)
        with (self.folder/'resources.csv').open('w',newline='') as file:
            writer = csv.DictWriter(file,fieldnames=RESOURCE_HEADER)
            writer.writeheader()
            writer.writerows(self.resources if snapshots is None else snapshots)
        with (self.folder/'gpu.devices.csv').open('w',newline='') as file:
            writer = csv.writer(file)
            writer.writerow(DEVICE_FIELDS)
            writer.writerows(self.devices if devices is None else devices)
        return binding_trace.audit(self.folder,self.rows if rows is None else rows)

    def test_retirement_reuse_material_mesh_and_upload_changes(self):
        report = self.inspect()
        self.assertEqual(report['frames'],3)
        for field, expected in dict(continued=4, mesh_changed=1, new_instances=5,
                                    ray_continued=4,ray_entered=3,ray_exited=0,
                                    ray_mesh_changed=1,ray_mesh_updated=1,
                                    instance_slot_reuses=4,mesh_slot_reuses=2,
                                    retired_instances=2, mesh_updated=1, material_changed=1).items():
            with self.subTest(field=field):
                self.assertEqual(report['totals'][field],expected)

    def test_repeated_write_does_not_replace_a_missing_instance(self):
        events = self.events.copy()
        # Both bindings are unchanged at the final draw. Aggregate counts match.
        events[events.index(event('bind',21,11,1),20)] = event('bind',20,10,1,2)
        with self.assertRaisesRegex(ValueError,'fresh binding'):
            self.inspect(events=events)

    def test_normalized_tracks_ignore_address_reuse_but_detect_mesh_or_material_changes(self):
        first = self.inspect()
        events = self.events.copy()
        events[events.index(event('mesh',30,102,202,1))] = event('mesh',30,300,400,1)
        second = self.inspect(events=events)
        summary = binding_trace.compare(first,second)
        self.assertEqual(summary['frames'],3)
        self.assertNotEqual(*summary['address_reuse'])
        events[events.index(event('bind',31,30,1))] = event('bind',31,30,1,2)
        with self.assertRaisesRegex(ValueError,'ticks 12 and 12'):
            binding_trace.compare(first,self.inspect(events=events))
        with self.assertRaises(ValueError):
            binding_trace.compare(first,None)

    def test_invalid_generations_addresses_and_bindings(self):
        for original, replacement in (
            (event('mesh',11,101,201,1),event('mesh',10,101,201,1)),
            (event('instance',20,120,220),event('instance',11,120,220)),
            (event('mesh',30,102,202,1),event('mesh',12,102,202,1)),
            (event('instance',23,122,222),event('instance',22,122,222)),
            (event('mesh',11,101,201,1),event('mesh',11,100,201,1)),
            (event('mesh',11,101,201,1),event('mesh',11,200,201,1)),
            (event('instance',21,121,221),event('instance',21,121,220)),
            (event('mesh',12,102,202,0),event('mesh',12,102,102,0)),
            (event('instance',20,120,220),event('instance',20,0,220)),
            (event('mesh',12,102,202,0),event('mesh',12,102,202,2)),
            (event('bind',22,12,1),event('bind',22,12,0)),
            (event('bind',31,30,1),event('bind',31,12,1)),
            (event('bind',31,30,1),event('bind',23,30,1)),
            (event('upload',30),event('upload',12)),
            (event('drop_mesh',12),event('drop_mesh',22)),
        ):
            events = self.events.copy()
            events[events.index(original)] = replacement
            with self.subTest(replacement=replacement), self.assertRaises(ValueError):
                self.inspect(events=events)

    def test_bound_mesh_requires_an_upload_and_live_generation_at_draw(self):
        # Preserve the total write count by duplicating another mesh's upload.
        events = self.events.copy()
        events[events.index(event('upload',11))] = event('upload',10)
        with self.assertRaises(ValueError):
            self.inspect(events=events)
        # Balance counts up to draw 80, but leave two live instances pointing
        # at the mesh retired immediately beforehand.
        events = self.events.copy()
        events.insert(events.index(event('draw',80)),event('drop_mesh',10))
        first = dict(self.resources[0],mesh_dropped=1,mesh_live=2)
        with self.assertRaises(ValueError):
            self.inspect(events=events[:events.index(event('draw',80))+1], snapshots=[first],
                         rows=self.rows[:2],devices=self.devices[:3])

    def test_cross_checks_every_resource_counter(self):
        mid = self.resources[1]
        for field in ('mesh_created','mesh_dropped','mesh_live','instance_created','instance_dropped',
                      'instance_live','bindings','mesh_writes','instance_writes','rebinds'):
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.inspect(snapshots=[self.resources[0],{**mid,field:mid[field]+1},self.resources[2]])

    def test_active_draw_resources_and_device_counts_must_match(self):
        for change in (
            dict(devices=self.devices[:-1]),
            dict(devices=self.devices+[(104,3,3)]),
            dict(devices=self.devices[:2]+[(80,3,1)]+self.devices[3:]),
            dict(devices=self.devices[:2]+[(80,2,2)]+self.devices[3:]),
            dict(devices=[*self.devices[:2],self.devices[3],self.devices[2],self.devices[4]]),
            dict(snapshots=self.resources[:-1]),
            dict(events=self.events[:-1]),
            dict(events=self.events+[event('draw',104)]),
            dict(rows=self.rows[:-1]),
        ):
            with self.subTest(input=list(change)), self.assertRaises(ValueError):
                self.inspect(**change)

    def test_event_rows_reject_invalid_shapes_and_negative_values(self):
        for row in (('mesh',10,100,200,1), event('upload',10,1),
                    ('draw',80,0,0,-1,0,0), event('unknown',10)):
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.inspect(events=[row,*self.events])

    # Frame 80 has two ray instances sharing a single BLAS. The raster
    # instance consumes a creation ordinal, but has no DXR slot.
    slot_rows = (
        (80,0,1,1,1), (80,1,2,1,1),
        (88,0,1,1,1), (88,1,2,2,1),
        (96,0,1,1,2), (96,1,2,2,1), (96,2,5,4,1),
    )

    def write_slots(self, rows):
        with (self.folder/'gpu.slots.csv').open('w',newline='') as file:
            writer = csv.writer(file)
            writer.writerow(('key','slot','instance','mesh','upload'))
            writer.writerows(rows)

    def test_slot_order_tracks_creation_ordinals_and_current_uploads(self):
        self.inspect()
        self.write_slots(self.slot_rows)
        report = binding_trace.audit(self.folder,self.rows,slots=True)
        self.assertEqual(report['slots']['checked'],7)

    def test_primary_pixel_counts_map_to_host_generations(self):
        self.inspect()
        self.write_slots(self.slot_rows)
        frame = dict(tick=12,pixels=8,hits=6,global_y=13,slot_hits=[0,2,4])
        def verify(*captures):
            return binding_trace.audit(self.folder,self.rows,slots=True,primary=dict(frames=captures))
        captured, = verify(frame)['primary_hits']
        self.assertEqual(captured['global_y'],13)
        self.assertEqual(captured['instances'],[
            dict(slot=1,instance_id=21,mesh_id=11,upload=1,hits=2,prior_slot=1),
            dict(slot=2,instance_id=31,mesh_id=30,upload=1,hits=4,prior_slot=None)])
        for change in (dict(tick=14),dict(slot_hits=[0,6]),dict(hits=5),dict(slot_hits=[0,-1,7])):
            with self.assertRaises(ValueError):
                verify(dict(frame,**change))
        with self.assertRaises(ValueError):
            verify(frame,frame)

    def test_slot_reassignment_is_distinct_from_moving_a_live_instance(self):
        events = self.events.copy()
        # Instance 20 changes to a raster mesh. Instance 21 moves to slot 0.
        index = events.index(event('bind',20,10,1,2))
        events[index] = event('bind',20,12,1,2)
        snapshots = [*self.resources[:2],dict(self.resources[2],rebinds=3)]
        devices = [*self.devices[:3],(88,1,1),self.devices[-1]]
        # Mesh 12 retires before the last draw and 20 is rebound to 10.
        self.inspect(events=events,snapshots=snapshots,devices=devices)
        self.write_slots([*self.slot_rows[:2],(88,0,2,2,1),*self.slot_rows[4:]])
        report = binding_trace.audit(self.folder,self.rows,slots=True)
        self.assertEqual(report['slots']['moved_instances'],2)
        self.assertEqual(report['slots']['reassigned_slots'],2)

    def test_require_matching_slot_version_flag_and_file(self):
        opts = dict(audit_bindings=True)
        old = dict(options=opts,experiment={})
        plan = dict(old,binding_trace_version=2,experiment=dict(AUDIT_SLOTS=1))
        self.assertFalse(binding_trace.slot_settings(old,self.folder))
        with self.assertRaises(ValueError):
            binding_trace.slot_settings(plan,self.folder)
        self.write_slots(self.slot_rows)
        self.assertTrue(binding_trace.slot_settings(plan,self.folder))
        for invalid in (old,dict(plan,options={}),dict(plan,binding_trace_version=2.0),
                        dict(plan,experiment={}),dict(plan,experiment=dict(AUDIT_SLOTS=True))):
            with self.assertRaises(ValueError):
                binding_trace.slot_settings(invalid,self.folder)

    def test_cannot_compare_slot_audit_to_count_only_capture(self):
        older = self.inspect()
        self.write_slots(self.slot_rows)
        report = binding_trace.audit(self.folder,self.rows,slots=True)
        with self.assertRaisesRegex(ValueError,'slot traces'):
            binding_trace.compare(older,report)
        self.assertEqual(binding_trace.compare(report,report)['slots']['checked'],7)

    def test_wrong_instance_mesh_or_upload_with_unchanged_frame_counts(self):
        self.inspect()
        cases = {
            # Swapping these two instances keeps both BLAS identities unchanged.
            'instances sharing a BLAS': {0:(80,0,2,1,1), 1:(80,1,1,1,1)},
            # Keep two distinct BLASes while associating each with the wrong instance.
            'wrong mesh association': {2:(88,0,1,2,1), 3:(88,1,2,1,1)},
            'stale mesh upload': {4:(96,0,1,1,1)},
            'retired instance at reused address': {6:(96,2,4,4,1)},
            'retired mesh at reused address': {6:(96,2,5,3,1)},
            'raster instance in a ray slot': {1:(80,1,3,3,1)},
        }
        for label, edits in cases.items():
            rows = list(self.slot_rows)
            for index,replacement in edits.items():
                rows[index] = replacement
            with self.subTest(case=label):
                self.write_slots(rows)
                with self.assertRaises(ValueError):
                    binding_trace.audit(self.folder,self.rows,slots=True)

    def test_slots_require_exact_sequence_for_each_active_frame(self):
        self.inspect()
        with self.assertRaises(ValueError):
            binding_trace.audit(self.folder,self.rows,slots=True)
        good = self.slot_rows
        cases = {
            'header only': (),
            'empty data row': (*good[:2], (), *good[2:]),
            'unrequested warmup': ((7,0,1,1,1), *good),
            'missing middle slot': (*good[:5], good[6]),
            'missing final slot': good[:-1],
            'extra final slot': (*good, (96,3,5,4,1)),
            'duplicate slot index': (good[0], (80,0,2,1,1), *good[2:]),
            'slot order': (good[1], good[0], *good[2:]),
            'frame order': (*good[2:4], *good[:2], *good[4:]),
        }
        for label, rows in cases.items():
            with self.subTest(case=label):
                self.write_slots(rows)
                with self.assertRaises(ValueError):
                    binding_trace.audit(self.folder,self.rows,slots=True)
