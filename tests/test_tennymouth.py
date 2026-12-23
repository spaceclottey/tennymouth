"""Run with: blender -b --factory-startup --python-exit-code 1 --python tests/test_tennymouth.py"""

import math
import sys
import tempfile
from pathlib import Path

import bpy
from mathutils import Vector

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import tennymouth as tm

tm.register()


def oval(w, h, z=1.0, n=60):
    return [Vector((w * math.cos(a), -0.6, z + h * math.sin(a))) for a in (2 * math.pi * i / n for i in range(n))]


def line(w, n=30):
    return [Vector((-w + 2 * w * i / (n - 1), -0.6, 1.0)) for i in range(n)]


def showing(rig, frame):
    """Slots whose mouths are visible at a frame, after drivers run."""
    bpy.context.scene.frame_set(frame)
    dg = bpy.context.evaluated_depsgraph_get()
    return {
        o["mouth_slot"]
        for o in bpy.context.scene.objects
        if o.parent == rig and "mouth_slot" in o and not o.hide_viewport and o.evaluated_get(dg).scale.x > 0.5
    }


def select(face, rig):
    bpy.ops.object.select_all(action="DESELECT")
    face.select_set(True)
    rig.select_set(True)
    bpy.context.view_layer.objects.active = rig


def talk(start, silent):
    scene = bpy.context.scene
    scene.frame_set(start)
    assert bpy.ops.mouthflaps.talk(on=True) == {"FINISHED"}
    scene.frame_set(silent)
    assert bpy.ops.mouthflaps.talk(on=False) == {"FINISHED"}
    assert bpy.ops.mouthflaps.generate_queued_flaps() == {"FINISHED"}


# A sphere head on a one-bone rig.
bpy.ops.wm.read_factory_settings(use_empty=True)
scene = bpy.context.scene
bpy.ops.mesh.primitive_uv_sphere_add(radius=0.5, location=(0, 0, 1), segments=48, ring_count=24)
face = bpy.context.object
bpy.ops.object.armature_add(location=(0, 0, 0.5))
rig = bpy.context.object
rig.name = "Hero"
rig.data.bones[0].name = "head"
face.parent = rig
face.parent_type = "BONE"
face.parent_bone = "head"
face.matrix_world.translation = (0, 0, 1)
bpy.context.view_layer.update()

# Setup
select(face, rig)
scene.cursor.location = (0, -0.5, 1)
assert bpy.ops.mouthflaps.setup(head_bone="head") == {"FINISHED"}
assert rig.data.bones["mouth"].parent.name == "head"
assert tm.active_rig(bpy.context) == rig
assert showing(rig, 1) == set(), "slot 0 should be blank"

# Drawn mouths
scene.frame_set(1)
a = tm.make_clay_mouth(rig, oval(0.10, 0.04), tm.next_free_slot(rig))["mouth_slot"]
scene.frame_set(20)
b = tm.make_clay_mouth(rig, line(0.08), tm.next_free_slot(rig), closed_loop=False)["mouth_slot"]
assert (a, b) == (1, 2)
assert showing(rig, 5) == {a} and showing(rig, 25) == {b}

# The mouth sits just off the face surface, facing the front.
scene.frame_set(5)
rim = next(o for o in scene.objects if o.get("mouth_rim") and o["mouth_slot"] == a)
ev = rim.evaluated_get(bpy.context.evaluated_depsgraph_get())
verts = [ev.matrix_world @ v.co for v in ev.to_mesh().vertices]
assert len(verts) > 1000
assert all(0.49 < (v - Vector((0, 0, 1))).length < 0.52 for v in verts)
assert all(v.y < -0.4 for v in verts)

# Smoothing archives the old one and keeps the slot
assert bpy.ops.mouthflaps.smooth_mouth() == {"FINISHED"}
assert showing(rig, 5) == {a}

# Talking shapes
for role, points in {
    "small": oval(0.06, 0.02),
    "medium": oval(0.08, 0.04),
    "wide": oval(0.09, 0.07),
    "closed": line(0.08),
}.items():
    tm.save_generic_flap(rig, points, role)
assert len(tm.generic_flaps(rig)) == 4

# Talking over a cut between two drawn mouths
talk(10, 40)
seen = [showing(rig, f) for f in range(1, 50)]
assert all(len(s) == 1 for s in seen), seen
assert seen[4] == {a} and seen[9] == {a}, "phrase starts on the drawn mouth"
assert seen[38] == {b} and seen[44] == {b}, "and ends on it"
assert len(set.union(*seen[9:39])) > 4, "flaps happened"
count = len(scene.objects)
talk(10, 40)
assert len(scene.objects) == count, "regenerating reuses the cached shapes"

# Close / stop
scene.frame_set(45)
assert bpy.ops.mouthflaps.close_mouth() == {"FINISHED"}
assert showing(rig, 46) - {a, b}
scene.frame_set(48)
assert bpy.ops.mouthflaps.anchor_only() == {"FINISHED"}
assert showing(rig, 49) == {b}

# Linked into a shot with a library override
with tempfile.TemporaryDirectory() as tmp:
    rig.animation_data.action = None
    rig["flap_enabled"] = 0
    col = bpy.data.collections.new("HERO")
    scene.collection.children.link(col)
    for o in (rig, *rig.children):
        for c in list(o.users_collection):
            c.objects.unlink(o)
        if not o.get("flap_generated"):
            col.objects.link(o)
    lib = str(Path(tmp) / "hero.blend")
    bpy.ops.wm.save_as_mainfile(filepath=lib)
    bpy.ops.wm.read_homefile(use_empty=True, use_factory_startup=True)
    shot_scene = bpy.context.scene
    with bpy.data.libraries.load(lib, link=True) as (src, dst):
        dst.collections = ["HERO"]
    dst.collections[0].override_hierarchy_create(shot_scene, bpy.context.view_layer)
    shot = next(o for o in shot_scene.objects if o.type == "ARMATURE")
    assert shot.override_library
    bpy.context.view_layer.objects.active = shot
    shot_scene.frame_set(1)
    s = tm.make_clay_mouth(shot, oval(0.10, 0.05), tm.next_free_slot(shot))["mouth_slot"]
    assert showing(shot, 3) == {s}
    talk(10, 30)
    seen = [showing(shot, f) for f in range(1, 40)]
    assert all(len(x) == 1 for x in seen), seen
    assert len(set.union(*seen)) > 2
    # and it all survives a save and reload
    path = str(Path(tmp) / "shot.blend")
    bpy.ops.wm.save_as_mainfile(filepath=path)
    bpy.ops.wm.open_mainfile(filepath=path)
    shot = next(o for o in bpy.context.scene.objects if o.type == "ARMATURE")
    assert [showing(shot, f) for f in range(1, 40)] == seen
    bpy.ops.wm.read_homefile(use_empty=True, use_factory_startup=True)

tm.unregister()
print("ALL OK")
