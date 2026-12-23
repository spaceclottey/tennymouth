"""Draw Mouths: draw 2D-style mouths straight onto a 3D face, then generate talking
flaps fitted to whichever mouth is showing.
"""

import bpy
import math
import json
import hashlib
from bpy.props import BoolProperty, IntProperty, FloatProperty, PointerProperty, StringProperty, EnumProperty
from mathutils import Vector, Matrix


def is_mouth_rig(o):
    return bool(o and o.type == "ARMATURE" and "mouth" in o.pose.bones and "_mouth_index" in o)


def active_rig(context):
    pinned = getattr(context.window_manager, "mouthflaps_pinned_rig", None)
    if is_mouth_rig(pinned):
        return pinned
    p = getattr(context, "active_pose_bone", None)
    if p and is_mouth_rig(p.id_data):
        return p.id_data
    o = context.object
    while o:
        if is_mouth_rig(o):
            return o
        o = o.parent
    rigs = [o for o in context.scene.objects if is_mouth_rig(o)]
    return rigs[0] if len(rigs) == 1 else None


def curves(rig):
    action = rig.animation_data.action if rig.animation_data else None
    if not action:
        return []
    return [
        f
        for layer in action.layers
        for strip in layer.strips
        for bag in strip.channelbags
        for f in bag.fcurves
    ]


def set_key(rig, owner, path, value, frame, constant=False):
    if path.startswith('["'):
        owner[path[2:-2]] = value
    else:
        setattr(owner, path, value)
    owner.keyframe_insert(data_path=path, frame=frame, group="Mouth")
    full = owner.path_from_id(path) if owner != rig else path
    for f in curves(rig):
        if f.data_path != full:
            continue
        for p in f.keyframe_points:
            if abs(p.co.x - frame) < 0.001:
                p.interpolation = "CONSTANT" if constant else "BEZIER"
                if not constant:
                    p.handle_left_type = p.handle_right_type = "AUTO_CLAMPED"
    rig.update_tag()


def set_keys_batched(rig, key, events, remove_start, remove_end):
    """Replace one keyed interval with constant keys, scanning its action once."""
    path = '["' + key + '"]'
    first = min(events)
    set_key(rig, rig, path, events[first], first, True)
    fcurves = [f for f in curves(rig) if f.data_path == path]
    if len(fcurves) != 1:
        raise ValueError(f"Expected one animation channel for {key}, found {len(fcurves)}")
    fc = fcurves[0]
    for i in range(len(fc.keyframe_points) - 1, -1, -1):
        if remove_start <= fc.keyframe_points[i].co.x <= remove_end:
            fc.keyframe_points.remove(fc.keyframe_points[i])
    for frame, value in sorted(events.items()):
        point = fc.keyframe_points.insert(float(frame), float(value), options={"FAST"})
        point.interpolation = "CONSTANT"
    fc.update()
    rig.update_tag()


def stop_old_talk_loop(rig, frame):
    """Some older rigs have their own looping talk cycle; keep it off under the flaps."""
    if "talking" in rig:
        set_key(rig, rig, '["talking"]', 0, frame, True)


FACING = {"-Y": (0, -1, 0), "Y": (0, 1, 0), "-X": (-1, 0, 0), "X": (1, 0, 0)}


def setup_rig(rig, face, head_bone, location, facing="-Y"):
    """Make a rig ready for drawn mouths: a 'mouth' bone, the mouth-slot properties
    and the driver that picks which mouth is visible. Slot 0 is a blank face."""
    if rig.library or rig.override_library:
        raise ValueError("Set up the character's own file, not a linked copy.")
    if "_mouth_index" in rig:
        raise ValueError("This rig is already set up.")
    if "mouth" not in rig.data.bones:
        if head_bone not in rig.data.bones:
            raise ValueError("Choose the head bone.")
        bpy.context.view_layer.objects.active = rig
        old_mode = rig.mode
        bpy.ops.object.mode_set(mode="EDIT")
        try:
            to_rig = rig.matrix_world.inverted()
            turn = to_rig.to_3x3()
            bone = rig.data.edit_bones.new("mouth")
            bone.head = to_rig @ Vector(location)
            bone.tail = to_rig @ (
                Vector(location) + Vector(FACING[facing]) * max(0.02, face.dimensions.z * 0.03)
            )
            bone.align_roll(turn @ Vector((0, 0, 1)))
            bone.parent = rig.data.edit_bones[head_bone]
            bone.use_deform = False
        finally:
            bpy.ops.object.mode_set(mode=old_mode)
    rig["mouth_surface"] = face
    rig["mouth_thickness"] = 1.0
    rig["mouth_shape"] = 0
    rig["flap_enabled"] = 0
    rig["flap_slot"] = 0
    rig["_mouth_index"] = 0.0
    rig["generic_flaps_json"] = "{}"
    rig["generic_flaps_archive_json"] = "[]"
    for key in ("mouth_shape", "flap_enabled", "flap_slot"):
        rig.property_overridable_library_set('["' + key + '"]', True)
    rig.id_properties_ui("mouth_shape").update(
        min=0, max=100000, description="Which drawn mouth is showing. 0 is blank"
    )
    rig.id_properties_ui("flap_enabled").update(min=0, max=1)
    rig.id_properties_ui("flap_slot").update(min=0, max=100000)
    rig.id_properties_ui("mouth_thickness").update(
        min=0.05, max=20.0, description="Rim and line thickness for newly drawn mouths"
    )
    d = rig.driver_add('["_mouth_index"]').driver
    for name, key in (("enabled", "flap_enabled"), ("flap", "flap_slot"), ("shape", "mouth_shape")):
        v = d.variables.new()
        v.name = name
        v.type = "SINGLE_PROP"
        v.targets[0].id = rig
        v.targets[0].data_path = '["' + key + '"]'
    d.type = "SCRIPTED"
    d.expression = "flap if enabled>0.5 else shape"
    rig["anchored_flaps_version"] = 1
    rig.update_tag()


class MOUTHFLAPS_OT_setup(bpy.types.Operator):
    bl_idname = "mouthflaps.setup"
    bl_label = "Set up mouth on this rig"
    bl_options = {"REGISTER", "UNDO"}
    bl_description = (
        "Select the face mesh, then shift-select the rig, and put the 3D cursor where the mouth goes"
    )
    head_bone: StringProperty(name="Head bone")
    facing: EnumProperty(name="Character faces", items=[(k, k, "") for k in FACING], default="-Y")

    def pick(self, context):
        rig = context.object
        faces = [o for o in context.selected_objects if o.type == "MESH"]
        return (rig if rig and rig.type == "ARMATURE" else None), (faces[0] if len(faces) == 1 else None)

    def invoke(self, context, event):
        rig, _ = self.pick(context)
        if rig:
            self.head_bone = next((b.name for b in rig.data.bones if b.name.lower() == "head"), "")
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        rig, _ = self.pick(context)
        if rig:
            self.layout.prop_search(self, "head_bone", rig.data, "bones")
        self.layout.prop(self, "facing")

    def execute(self, context):
        rig, face = self.pick(context)
        if not rig or not face:
            self.report({"ERROR"}, "Select one face mesh, then shift-select the rig so it is active.")
            return {"CANCELLED"}
        try:
            setup_rig(rig, face, self.head_bone, context.scene.cursor.location, self.facing)
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        return {"FINISHED"}


class MOUTHFLAPS_OT_talk(bpy.types.Operator):
    bl_idname = "mouthflaps.talk"
    bl_label = "Custom mouth talking"
    bl_options = {"REGISTER", "UNDO"}
    bl_description = "Talk ON: press on the first talking frame. Talk OFF: press on the first silent frame. This queues the phrase; press Generate to build the flaps"
    on: BoolProperty(default=True)

    def execute(self, context):
        rig = active_rig(context)
        if not rig or rig.library:
            self.report({"ERROR"}, "Select or pin an editable character rig.")
            return {"CANCELLED"}
        frame = context.scene.frame_current
        pending = "_custom_flap_phrase_start"
        if self.on:
            if pending in rig:
                self.report(
                    {"ERROR"},
                    f"Talk ON is already marked at frame {int(rig[pending])}. Go to the phrase end and press OFF.",
                )
                return {"CANCELLED"}
            if rig.get("anchored_flaps_version") != 1:
                self.report({"ERROR"}, "Set up the mouth on this rig first.")
                return {"CANCELLED"}
            bank = generic_flaps(rig)
            if len([role for role, _, _ in FLAP_ROLES if role != "closed" and role in bank]) < 2:
                self.report({"ERROR"}, NEED_FLAPS)
                return {"CANCELLED"}
            rig[pending] = frame
            self.report(
                {"INFO"},
                f"Start marked at {frame}. Press OFF at the first silent frame, then Generate queued phrases when you have marked them all.",
            )
            return {"FINISHED"}
        if pending not in rig:
            self.report({"ERROR"}, "Press Talk ON at the first talking frame before pressing Talk OFF.")
            return {"CANCELLED"}
        start = int(rig[pending])
        if frame - start < 6:
            self.report(
                {"ERROR"},
                f"Choose an OFF frame at least six frames after {start}; the ON marker is still there.",
            )
            return {"CANCELLED"}
        queue = json.loads(rig.get("_custom_flap_pending_json", "[]"))
        item = {"start": start, "end": frame - 1}
        if item not in queue:
            queue.append(item)
        queue.sort(key=lambda r: (r["start"], r["end"]))
        rig["_custom_flap_pending_json"] = json.dumps(queue)
        del rig[pending]
        self.report(
            {"INFO"},
            f"Queued frames {start}–{frame-1}. Press Talk ON/OFF for more ranges, then Generate queued phrases.",
        )
        return {"FINISHED"}


class MOUTHFLAPS_OT_generate_queued_flaps(bpy.types.Operator):
    bl_idname = "mouthflaps.generate_queued_flaps"
    bl_label = "Generate queued custom flaps"
    bl_options = {"REGISTER", "UNDO"}
    bl_description = "Build talking flaps for every queued phrase, using the talking settings below. Regenerating a phrase replaces its old flaps"

    def execute(self, context):
        rig = active_rig(context)
        if not rig:
            return {"CANCELLED"}
        queue = json.loads(rig.get("_custom_flap_pending_json", "[]"))
        if rig.library:
            self.report({"ERROR"}, LINKED)
            return {"CANCELLED"}
        if not queue:
            self.report({"WARNING"}, "No queued phrases. Mark each range with Talk ON and Talk OFF first.")
            return {"CANCELLED"}
        previous_end = -(10**12)
        for item in queue:
            if item["start"] <= previous_end:
                self.report(
                    {"ERROR"},
                    "Queued phrases overlap. Remove or re-mark ranges so each starts after the previous range ends.",
                )
                return {"CANCELLED"}
            previous_end = item["end"]
            if item["end"] - item["start"] + 1 < 6:
                self.report({"ERROR"}, f'Phrase {item["start"]}–{item["end"]} is shorter than six frames.')
                return {"CANCELLED"}
        settings = context.scene.mouthflaps
        wm = context.window_manager
        wm.progress_begin(0, len(queue))
        totals = {"phrases": 0, "anchors": 0, "new_variants": 0, "keys": 0}
        try:
            for i, item in enumerate(queue, 1):
                result = build_anchored_range(
                    rig,
                    item["start"],
                    item["end"],
                    speed=settings.speed,
                    anchor_every=settings.anchor_every,
                    ending=settings.ending,
                    intensity=settings.opening,
                    closed_every=settings.closed_every,
                )
                totals["phrases"] += 1
                totals["anchors"] += result["anchors"]
                totals["new_variants"] += result["variants"]
                totals["keys"] += result["keys"]
                wm.progress_update(i)
        except Exception as error:
            rig["_custom_flap_pending_json"] = json.dumps(queue[totals["phrases"] :])
            self.report(
                {"ERROR"},
                f'Stopped after {totals["phrases"]} phrases: {error}. Remaining ranges are still queued.',
            )
            return {"CANCELLED"}
        finally:
            wm.progress_end()
        rig["_custom_flap_pending_json"] = "[]"
        self.report(
            {"INFO"},
            f'Generated {totals["phrases"]} phrases. Added {totals["new_variants"]} new shapes; cached shapes were reused.',
        )
        return {"FINISHED"}


class MOUTHFLAPS_OT_clear_queued_flaps(bpy.types.Operator):
    bl_idname = "mouthflaps.clear_queued_flaps"
    bl_label = "Clear queued custom-flap ranges"
    bl_options = {"REGISTER", "UNDO"}
    bl_description = "Forget the queued phrases (and an unfinished Talk ON) without generating them. Flaps already generated are kept"

    def execute(self, context):
        rig = active_rig(context)
        if not rig:
            return {"CANCELLED"}
        rig["_custom_flap_pending_json"] = "[]"
        if "_custom_flap_phrase_start" in rig:
            del rig["_custom_flap_phrase_start"]
        self.report({"INFO"}, "Queued phrase ranges cleared.")
        return {"FINISHED"}


def smooth_outline(points, smoothing=1.0, count=128, cyclic=True):
    """Turn a shaky mouse stroke into a clean outline (a loop) or line (open).
    Loops: trims the overlap where the stroke meets its start, and rescales so the
    area (mouth size) is kept. Lines: the two ends stay where they were drawn."""
    pts = [Vector(p) for p in points]
    sample = pts[:: max(1, len(pts) // 60)]
    diameter = max((a - b).length for a in sample for b in sample)
    if cyclic and len(pts) > 12:
        j = min(range(int(len(pts) * 0.7), len(pts)), key=lambda i: (pts[i] - pts[0]).length)
        if (pts[j] - pts[0]).length < diameter * 0.15:
            pts = pts[: j + 1]
    n = len(pts) if cyclic else len(pts) - 1
    seg = [(pts[(i + 1) % len(pts)] - pts[i]).length for i in range(n)]
    total = sum(seg)
    if total <= 0:
        return pts
    out = []
    i = 0
    acc = 0.0
    steps = count if cyclic else count - 1
    for k in range(count):
        d = total * k / steps
        while i < n - 1 and acc + seg[i] < d:
            acc += seg[i]
            i += 1
        t = min(1.0, (d - acc) / seg[i]) if seg[i] > 0 else 0
        out.append(pts[i].lerp(pts[(i + 1) % len(pts)], t))

    def area(p):
        v = Vector()
        for a, b in zip(p, p[1:] + p[:1]):
            v += a.cross(b)
        return v.length / 2

    a0 = area(out)
    sigma = max(0.01, smoothing * count * 0.025)
    r = int(sigma * 3)
    kernel = [math.exp(-(x * x) / (2 * sigma * sigma)) for x in range(-r, r + 1)]
    if cyclic:
        ks = sum(kernel)
        out = [
            sum((out[(k + x) % count] * w for x, w in zip(range(-r, r + 1), kernel)), Vector()) / ks
            for k in range(count)
        ]
        c = sum(out, Vector()) / count
        a1 = area(out)
        if a1 > 0:
            f = math.sqrt(a0 / a1)
            out = [c + (p - c) * f for p in out]
    else:
        # Blur with the window shrinking near the ends, so the ends are not pulled in.
        sm = []
        for k in range(count):
            h = min(r, k, count - 1 - k)
            ws = kernel[r - h : r + h + 1]
            sm.append(sum((out[k + x] * w for x, w in zip(range(-h, h + 1), ws)), Vector()) / sum(ws))
        out = sm
    return out


LINKED = "This character is linked without a library override. Make a library override first."
NEED_FLAPS = (
    "Draw at least two open talking shapes first (in the character's own file, if it is linked here)."
)


def _is_shot(rig):
    return bool(rig.override_library) and not rig.library


def shot_mouth_collection(rig, scene):
    root = next((c for c in bpy.data.collections if not c.library and c.get("mouth_rig") == rig), None)
    if root is None:
        root = bpy.data.collections.new(rig.name + "_shot_mouths")
        root["mouth_rig"] = rig
    if root.name not in scene.collection.children and root not in scene.collection.children_recursive:
        scene.collection.children.link(root)
    return root


def surface_unit(body):
    """Shrinkwrap offsets are measured in the face object's own units. A face
    can be stored at 0.001 scale, so a world-space gap must be divided by the face's scale,
    or the mouth sits exactly on the skin and the face clips through it."""
    s = body.matrix_world.to_scale()
    avg = (abs(s.x) + abs(s.y) + abs(s.z)) / 3
    return 1 / avg if avg > 1e-9 else 1.0


def _is_local(o):
    return not o.library and not o.override_library


def next_free_slot(rig):
    used = [
        int(o["mouth_slot"]) for o in bpy.data.objects if o.parent == rig and o.get("mouth_slot") is not None
    ]
    return max([1, int(rig.get("custom_mouth_next_slot", 1))] + [u + 1 for u in used])


def show_slot(rig, slot):
    """Switch the rig to a mouth slot, and key it on the current frame (Constant),
    so a mouth drawn while animating holds from the frame it was drawn on.
    Returns a warning if talking flaps are on at that frame, which override the slot."""
    set_key(rig, rig, '["mouth_shape"]', slot, bpy.context.scene.frame_current, True)
    rig["custom_mouth_next_slot"] = max(slot + 1, int(rig.get("custom_mouth_next_slot", 1)))
    rig.update_tag()
    hidden = any(float(rig.get(k, 0)) > 0.5 for k in ("flap_enabled", "talking"))
    return " (talking flaps are on at this frame, so they hide it)" if hidden else ""


def reset_side_offset(rig):
    """Put the mouth's side offset back to zero (keyed if it is animated)."""
    pb = rig.pose.bones.get("mouth")
    if pb is None or "profile" not in pb or abs(float(pb["profile"])) < 1e-6:
        return
    try:
        if any(f.data_path == 'pose.bones["mouth"]["profile"]' for f in curves(rig)):
            set_key(rig, pb, '["profile"]', 0.0, bpy.context.scene.frame_current)
        else:
            pb["profile"] = 0.0
    except Exception as e:
        print("Could not reset the mouth side offset:", e)
    rig.update_tag()
    bpy.context.view_layer.update()


def face_surface(rig):
    """The face the mouth is fitted to. In a shot this must be the character's
    overridden body: the plain library copy stays where the character was modelled."""
    body = rig.get("mouth_surface")
    if body is None or not body.library or not _is_shot(rig):
        return body
    root = rig.override_library.hierarchy_root
    for o in bpy.data.objects:
        if (
            o.override_library
            and o.override_library.reference == body
            and o.override_library.hierarchy_root == root
        ):
            return o
    return next(
        (o for o in bpy.data.objects if o.override_library and o.override_library.reference == body), body
    )


def gate_mouth_stack(obj):
    """Only run a mouth's modifiers while its slot is showing."""
    rig = obj.parent
    slot = int(obj["mouth_slot"])
    for m in obj.modifiers:
        for prop in ("show_viewport", "show_render"):
            d = m.driver_add(prop).driver
            d.type = "SCRIPTED"
            v = d.variables.new()
            v.name = "idx"
            v.type = "SINGLE_PROP"
            v.targets[0].id = rig
            v.targets[0].data_path = '["_mouth_index"]'
            d.expression = f"abs(idx-({slot}))<0.5"


LINE_RADIUS = 0.0035  # closed-mouth lines are one fixed thickness, whatever their length


def make_clay_mouth(
    rig, world_points, slot, replace=True, smoothing=1.5, closed_loop=True, activate=True, reset_profile=True
):
    """Build a drawn mouth in a slot.
    closed_loop=True: black filled mouth with a rounded raised rim on its outline.
    closed_loop=False: a closed (shut) mouth, one rounded black line along the stroke."""
    import bmesh
    from mathutils.geometry import tessellate_polygon

    if rig.library:
        raise ValueError(LINKED)
    shot = _is_shot(rig)
    # In a shot, the rig's own mouths come from its library and cannot be archived;
    # redrawing one of those makes a new shot mouth slot instead.
    if (
        shot
        and replace
        and any(
            o.parent == rig and o.get("mouth_slot") == slot and not _is_local(o) for o in bpy.data.objects
        )
    ):
        slot = next_free_slot(rig)
    body = face_surface(rig)
    if body is None:
        raise ValueError("Rig has no mouth surface target")
    points = [Vector(p) for p in world_points]
    thick = float(rig.get("mouth_thickness", 1.0))
    need = 3 if closed_loop else 2
    if len(points) < need:
        raise ValueError("Draw a longer stroke")
    if closed_loop and (points[-1] - points[0]).length < 0.0005:
        points.pop()
    # Even out hand jitter so the fill and rim follow a smooth curve.
    if smoothing > 0 and len(points) >= 8:
        points = smooth_outline(points, smoothing, 128 if closed_loop else 64, closed_loop)
    elif len(points) > 100:
        points = points[:: math.ceil(len(points) / 100)]
    if len(points) < need:
        raise ValueError("Draw a longer stroke")
    center = sum(points, Vector()) / len(points)
    if shot:
        # Mouths drawn while animating live in this shot file, next to the character.
        # One collection per shot rig, linked into the scene being animated. A shared
        # name-based collection was only linked into the first scene it was made in,
        # so mouths drawn in other shot scenes of the same file were invisible.
        root = shot_mouth_collection(rig, bpy.context.scene)
    else:
        root = next(iter(rig.users_collection), bpy.context.scene.collection)
    # Archive replaced artwork without deleting its geometry or drivers.
    if replace:
        archive = bpy.data.collections.get(rig.name + "_Mouth_Archive") or bpy.data.collections.new(
            rig.name + "_Mouth_Archive"
        )
        if archive.name not in root.children:
            root.children.link(archive)
        for old in list(bpy.data.objects):
            if old.parent != rig or old.get("mouth_slot", -1) != slot or not _is_local(old):
                continue
            old.hide_viewport = True
            old.hide_render = True
            for c in list(old.users_collection):
                c.objects.unlink(old)
            archive.objects.link(old)
    # A new mouth starts from a centred face: clear the side offset first, so the
    # drawing is anchored to the unshifted mouth bone and the slider reads 0 again.
    if reset_profile:
        reset_side_offset(rig)
    pb = rig.pose.bones["mouth"]
    P = rig.matrix_world @ pb.matrix @ Matrix.Translation((0, pb.length, 0))
    mat = bpy.data.materials.get("Drawn mouth solid black center")
    if mat is None:
        mat = bpy.data.materials.new("Drawn mouth solid black center")
        mat.use_nodes = True
        shader = mat.node_tree.nodes.get("Principled BSDF")
        shader.inputs["Base Color"].default_value = (0, 0, 0, 1)
        shader.inputs["Roughness"].default_value = 0.8
        shader.inputs["Specular IOR Level"].default_value = 0.0
        mat.diffuse_color = (0, 0, 0, 1)
    ob = None
    if closed_loop:
        triangles = tessellate_polygon([points])
        if not triangles:
            raise ValueError("The outline could not be filled. Try a simple closed outline.")
        faces = [
            tuple(
                (
                    v
                    if isinstance(v, int)
                    else min(range(len(points)), key=lambda i: (points[i] - v).length_squared)
                )
                for v in tri
            )
            for tri in triangles
        ]
        me = bpy.data.meshes.new(f"Clay mouth {slot}")
        me.from_pydata([p - center for p in points], [], faces)
        bm = bmesh.new()
        bm.from_mesh(me)
        bmesh.ops.subdivide_edges(bm, edges=list(bm.edges), cuts=3, use_grid_fill=True)
        bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))
        bm.to_mesh(me)
        bm.free()
        ob = bpy.data.objects.new(f"Mouth_DRAWN_{slot:03}", me)
        root.objects.link(ob)
        ob.parent = rig
        ob.parent_type = "BONE"
        ob.parent_bone = "mouth"
        ob.matrix_parent_inverse = P.inverted()
        ob.matrix_basis = Matrix.Translation(center)
        wrap = ob.modifiers.new("Conform to face", "SHRINKWRAP")
        wrap.target = body
        wrap.wrap_method = "NEAREST_SURFACEPOINT"
        wrap.wrap_mode = "OUTSIDE_SURFACE"
        wrap.offset = 0.0025 * thick * surface_unit(body)
        solid = ob.modifiers.new("Clay thickness", "SOLIDIFY")
        solid.thickness = 0.0015 * thick
        solid.offset = 1.0
        bevel = ob.modifiers.new("Soft clay edge", "BEVEL")
        bevel.width = 0.0006 * thick
        bevel.segments = 3
        me.materials.append(mat)
        for p in me.polygons:
            p.use_smooth = True
        ob["mouth_slot"] = slot
        ob["hand_drawn"] = True
        if hasattr(ob, "visible_shadow"):
            ob.visible_shadow = False
    # Fit the outline to the face BEFORE giving it thickness. Shrinkwrapping a
    # finished tube would flatten it and erase the raised lip.
    size = max((a - b).length for a in points for b in points)
    radius = max(0.0008 * thick, min(0.003 * thick, size * 0.03)) if closed_loop else LINE_RADIUS * thick
    edge_mesh = bpy.data.meshes.new(f"Clay mouth rim {slot}")
    edges = [(i, i + 1) for i in range(len(points) - 1)] + ([(len(points) - 1, 0)] if closed_loop else [])
    edge_mesh.from_pydata([p - center for p in points], edges, [])
    rim = bpy.data.objects.new(
        f"Mouth_DRAWN_RIM_{slot:03}" if closed_loop else f"Mouth_DRAWN_LINE_{slot:03}", edge_mesh
    )
    root.objects.link(rim)
    rim.parent = rig
    rim.parent_type = "BONE"
    rim.parent_bone = "mouth"
    rim.matrix_parent_inverse = P.inverted()
    rim.matrix_basis = Matrix.Translation(center)
    fit = rim.modifiers.new("Fit rim centerline to face", "SHRINKWRAP")
    fit.target = body
    fit.wrap_method = "NEAREST_SURFACEPOINT"
    fit.wrap_mode = "OUTSIDE_SURFACE"
    fit.offset = (0.004 * thick + radius * 0.25) * surface_unit(body)
    tree = bpy.data.node_groups.new(f"Rounded clay mouth rim {slot}", "GeometryNodeTree")
    tree.interface.new_socket(name="Geometry", in_out="INPUT", socket_type="NodeSocketGeometry")
    tree.interface.new_socket(name="Geometry", in_out="OUTPUT", socket_type="NodeSocketGeometry")
    nodes = tree.nodes
    links = tree.links
    inp = nodes.new("NodeGroupInput")
    out = nodes.new("NodeGroupOutput")
    path = nodes.new("GeometryNodeMeshToCurve")
    profile = nodes.new("GeometryNodeCurvePrimitiveCircle")
    profile.inputs["Resolution"].default_value = 12
    profile.inputs["Radius"].default_value = radius
    rim_mat = bpy.data.materials.get("Drawn mouth rim black clay")
    if rim_mat is None:
        rim_mat = mat.copy()
        rim_mat.name = "Drawn mouth rim black clay"
        rim_mat.node_tree.nodes.get("Principled BSDF").inputs["Specular IOR Level"].default_value = 0.18
    tube = nodes.new("GeometryNodeCurveToMesh")
    material = nodes.new("GeometryNodeSetMaterial")
    material.inputs["Material"].default_value = rim_mat
    smooth = nodes.new("GeometryNodeSetShadeSmooth")
    smooth.domain = "FACE"
    links.new(inp.outputs["Geometry"], path.inputs["Mesh"])
    # Fitting to the face snaps the centerline onto its flat polygons; blur along
    # the curve afterwards so the rim reads as one smooth rounded line.
    resample = nodes.new("GeometryNodeResampleCurve")
    resample.inputs["Count"].default_value = 256
    blur = nodes.new("GeometryNodeBlurAttribute")
    blur.data_type = "FLOAT_VECTOR"
    blur.inputs["Iterations"].default_value = 12
    setpos = nodes.new("GeometryNodeSetPosition")
    position = nodes.new("GeometryNodeInputPosition")
    links.new(path.outputs["Curve"], resample.inputs["Curve"])
    links.new(resample.outputs["Curve"], setpos.inputs["Geometry"])
    links.new(position.outputs["Position"], blur.inputs["Value"])
    links.new(blur.outputs["Value"], setpos.inputs["Position"])
    links.new(setpos.outputs["Geometry"], tube.inputs["Curve"])
    links.new(profile.outputs["Curve"], tube.inputs["Profile Curve"])
    shaped = tube.outputs["Mesh"]
    if not closed_loop:
        # Round the two ends of the line with a ball the same size as the tube.
        ends = nodes.new("GeometryNodeCurveEndpointSelection")
        ball = nodes.new("GeometryNodeMeshUVSphere")
        ball.inputs["Radius"].default_value = radius
        ball.inputs["Segments"].default_value = 12
        ball.inputs["Rings"].default_value = 6
        caps = nodes.new("GeometryNodeInstanceOnPoints")
        real = nodes.new("GeometryNodeRealizeInstances")
        join = nodes.new("GeometryNodeJoinGeometry")
        links.new(setpos.outputs["Geometry"], caps.inputs["Points"])
        links.new(ends.outputs["Selection"], caps.inputs["Selection"])
        links.new(ball.outputs["Mesh"], caps.inputs["Instance"])
        links.new(caps.outputs["Instances"], real.inputs["Geometry"])
        links.new(tube.outputs["Mesh"], join.inputs["Geometry"])
        links.new(real.outputs["Geometry"], join.inputs["Geometry"])
        shaped = join.outputs["Geometry"]
    links.new(shaped, material.inputs["Geometry"])
    links.new(material.outputs["Geometry"], smooth.inputs["Geometry"])
    links.new(smooth.outputs["Geometry"], out.inputs["Geometry"])
    rounded = rim.modifiers.new("Rounded raised black rim" if closed_loop else "Rounded black line", "NODES")
    rounded.node_group = tree
    edge_mesh.materials.append(rim_mat)
    rim["mouth_slot"] = slot
    rim["hand_drawn"] = True
    rim["mouth_rim"] = True
    rim["closed_loop"] = closed_loop
    rim["rim_radius"] = radius
    if ob:
        ob["rim_object"] = rim
    if hasattr(rim, "visible_shadow"):
        rim.visible_shadow = False
    for part in ((ob, rim) if ob else (rim,)):
        for axis in range(3):
            d = part.driver_add("scale", axis).driver
            v = d.variables.new()
            v.name = "idx"
            v.type = "SINGLE_PROP"
            v.targets[0].id = rig
            v.targets[0].data_path = '["_mouth_index"]'
            d.expression = f"1 if abs(idx-{slot})<0.5 else 0"
    for created in ((ob, rim) if ob else (rim,)):
        gate_mouth_stack(created)
    part = ob or rim
    part["mouth_slot"] = slot
    part["slot_warning"] = show_slot(rig, slot) if activate else ""
    return part


def drawn_outline(rig, slot):
    """World-space stroke of the visible drawn mouth in a slot, and whether it is a loop."""
    for rim in bpy.data.objects:
        if (
            rim.parent == rig
            and rim.get("mouth_rim")
            and rim.get("mouth_slot") == slot
            and not rim.hide_viewport
        ):
            return [rim.matrix_world @ v.co for v in rim.data.vertices], bool(rim.get("closed_loop", True))
    return None, True


class MOUTHFLAPS_OT_smooth_mouth(bpy.types.Operator):
    bl_idname = "mouthflaps.smooth_mouth"
    bl_label = "Smooth drawn mouth"
    bl_options = {"REGISTER", "UNDO"}
    bl_description = (
        "Rebuild the drawn mouth in the current slot with a smoother outline. The old version is archived"
    )

    def execute(self, context):
        rig = active_rig(context)
        if not rig or rig.library:
            self.report({"ERROR"}, LINKED)
            return {"CANCELLED"}
        slot = int(rig.get("mouth_shape", 0))
        pts, loop = drawn_outline(rig, slot)
        if not pts:
            self.report({"ERROR"}, f"No drawn mouth in slot {slot}")
            return {"CANCELLED"}
        try:
            make_clay_mouth(rig, pts, slot, True, closed_loop=loop)
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        self.report({"INFO"}, f"Smoothed drawn mouth in slot {slot}; previous version archived")
        return {"FINISHED"}


FLAP_ROLES = (
    ("closed", "Closed line", "A shut mouth"),
    ("small", "Small opening", "A restrained speaking opening"),
    ("medium", "Medium opening", "Your ordinary speaking mouth"),
    ("wide", "Wide open", "A stronger opening"),
    ("round", "Round", "A rounded or pursed opening"),
) + tuple((f"extra_{i}", f"Flap drawing {i+5}", "An additional custom speaking mouth") for i in range(1, 12))


def generic_flaps(rig):
    # Source-owned artwork stays shared by all linked instances.
    owner = rig.override_library.reference if rig.override_library else rig
    return json.loads(owner.get("generic_flaps_json", "{}"))


def mouth_plane(rig):
    dg = bpy.context.evaluated_depsgraph_get()
    ev = rig.evaluated_get(dg)
    matrix = ev.matrix_world @ ev.pose.bones["mouth"].matrix
    return matrix.to_3x3().col[0].normalized(), matrix.to_3x3().col[2].normalized()


def save_generic_flap(rig, points, role):
    if rig.library or rig.override_library:
        raise ValueError("Draw talking shapes in the character's own file, not a linked copy.")
    if role not in dict((r[0], r[1]) for r in FLAP_ROLES):
        raise ValueError("Unknown talking shape")
    closed = role != "closed"
    need = 3 if closed else 2
    if len(points) < need:
        raise ValueError("Draw a longer stroke")
    points = smooth_outline([Vector(p) for p in points], 1.5, 128 if closed else 64, closed)
    x, y = mouth_plane(rig)
    uv = [(p.dot(x), p.dot(y)) for p in points]
    cx = (min(p[0] for p in uv) + max(p[0] for p in uv)) / 2
    cy = (min(p[1] for p in uv) + max(p[1] for p in uv)) / 2
    width = max(p[0] for p in uv) - min(p[0] for p in uv)
    if width < 1e-5:
        raise ValueError("Face the character and draw a mouth with visible width.")
    bank = generic_flaps(rig)
    if role in bank:
        archive = json.loads(rig.get("generic_flaps_archive_json", "[]"))
        archive.append({"role": role, "drawing": bank[role]})
        rig["generic_flaps_archive_json"] = json.dumps(archive)
    bank[role] = {
        "points": [(u - cx, v - cy) for u, v in uv],
        "width": width,
        "height": max(p[1] for p in uv) - min(p[1] for p in uv),
        "closed_loop": closed,
    }
    rig["generic_flaps_json"] = json.dumps(bank)
    return bank[role]


def mouth_world_outline(rig, slot):
    parts = [
        o
        for o in bpy.data.objects
        if o.parent == rig
        and o.get("mouth_slot") == slot
        and not o.hide_viewport
        and not o.get("flap_generated")
    ]
    if not parts:
        raise ValueError(f"No drawn mouth in slot {slot}. Draw one and key it before this phrase")
    ob = next((o for o in parts if o.get("mouth_rim")), parts[0])
    dg = bpy.context.evaluated_depsgraph_get()
    ev = rig.evaluated_get(dg)
    eo = ob.evaluated_get(dg)
    bone = ev.pose.bones[ob.parent_bone]
    parent = ev.matrix_world @ bone.matrix @ Matrix.Translation((0, bone.length, 0))
    rotation = (
        eo.rotation_quaternion if eo.rotation_mode == "QUATERNION" else eo.rotation_euler.to_quaternion()
    )
    # Visibility scale is deliberately omitted, even when talking hides the anchor.
    matrix = parent @ ob.matrix_parent_inverse @ Matrix.LocRotScale(eo.location, rotation, Vector((1, 1, 1)))
    return [matrix @ v.co for v in ob.data.vertices], bool(ob.get("closed_loop", True))


def _drawn_slots(rig, start, end, scene):
    """Read ordinary keyed mouth choices without evaluating the scene per frame."""
    anim = rig.animation_data
    driven = anim and any(f.data_path == '["mouth_shape"]' for f in anim.drivers)
    tracks = anim and anim.use_nla and any(not t.mute for t in anim.nla_tracks)
    action = anim.action if anim else None
    fc = [f for f in curves(rig) if f.data_path == '["mouth_shape"]' and not f.mute]
    if action and len(fc) == 1 and not driven and not tracks:
        return {frame: int(round(fc[0].evaluate(frame))) for frame in range(start, end + 1)}, False
    old = scene.frame_current
    slots = {}
    for frame in range(start, end + 1):
        scene.frame_set(frame)
        slots[frame] = int(
            round(rig.evaluated_get(bpy.context.evaluated_depsgraph_get()).get("mouth_shape", 0))
        )
    scene.frame_set(old)
    return slots, True


def fit_flap_points(rig, anchor, bank, intensity=1.0):
    points, _ = mouth_world_outline(rig, anchor)
    x, y = mouth_plane(rig)
    origin = sum(points, Vector()) / len(points)
    uv = [((p - origin).dot(x), (p - origin).dot(y)) for p in points]
    lo = min(p[0] for p in uv)
    hi = max(p[0] for p in uv)
    width = hi - lo
    if width < 1e-5:
        raise ValueError("The anchor mouth has no measurable width")
    left = [p for p in uv if p[0] <= lo + width * 0.12]
    right = [p for p in uv if p[0] >= hi - width * 0.12]
    slope = (sum(p[1] for p in right) / len(right) - sum(p[1] for p in left) / len(left)) / width
    slope = max(-0.7, min(0.7, slope))
    tilted = (x + y * slope).normalized()
    vertical = (y - x * slope).normalized()
    # The closed line keeps one common library scale.
    reference = bank.get("medium") or bank.get("small") or next(v for k, v in bank.items() if k != "closed")
    sx = width / reference["width"]
    height = max(p[1] for p in uv) - min(p[1] for p in uv)
    target_height = max(width * 0.16, min(width * 0.55, height * 0.9)) * intensity

    # Every open flap opens to the same height, however big it was drawn. Scale
    # evenly so the drawn proportions survive; only very wide drawings (slits)
    # are narrowed, so they never grow past 1.2x the anchor's width.
    def scales(role, data):
        if role == "closed":
            return sx, sx
        s = target_height / max(data["height"], 1e-5)
        return min(s, width * 1.2 / max(data["width"], 1e-5)), s

    center = origin + x * ((lo + hi) / 2) + y * ((min(p[1] for p in uv) + max(p[1] for p in uv)) / 2)
    fitted = {}
    for role, data in bank.items():
        su, sv = scales(role, data)
        fitted[role] = [center + tilted * (u * su) + vertical * (v * sv) for u, v in data["points"]]
    return fitted


def anchored_sequence(anchors, start, end, speed, anchor_every, ending):
    # Return labels; resolve to generated slots separately. Deterministic on scrubbing.
    result = {}
    block_start = start
    previous = None
    for f in range(start, end + 1):
        anchor = anchors[f]
        if anchor != previous:
            block_start = f
        step = (f - block_start) // speed
        role = "anchor" if step % (anchor_every + 1) == 0 else "flap"
        result[f] = (anchor, role, step, block_start)
        previous = anchor
    hold = 3
    for f in range(max(start, end - hold + 1), end + 1):
        result[f] = (anchors[f], "anchor", 0, f)
    if ending == "CLOSE":
        for f in range(max(start, end - 4), end - 1):
            result[f] = (anchors[f], "anchor", 0, f)
        for f in range(max(start, end - 1), end + 1):
            result[f] = (anchors[f], "closed", 0, f)
    return result


def _noise(*values):
    # Repeatable 0..1 value, so regenerating the same phrase gives the same result.
    return int.from_bytes(hashlib.sha256(repr(values).encode()).digest()[:4], "little") / 2**32


_open_sequences = {}


def _open_index(anchor, block_start, n, count):
    # Random but repeatable walk through the drawings; never the same one twice in a row.
    seq = _open_sequences.setdefault((anchor, block_start, count), [])
    while len(seq) <= n:
        i = len(seq)
        if i == 0:
            seq.append(int(_noise("open", anchor, block_start, 0) * count))
        else:
            seq.append((seq[-1] + 1 + int(_noise("open", anchor, block_start, i) * (count - 1))) % count)
    return seq[n]


def flap_role(step, anchor, roles, anchor_every, closed_every, block_start=0):
    flap_number = step - 1 - step // (anchor_every + 1)
    if closed_every:
        # About one flap in closed_every is closed, at irregular spacing, never twice in a row.
        def picked(n):
            return n >= 0 and _noise("closed", anchor, block_start, n) < 1 / closed_every

        if picked(flap_number) and not picked(flap_number - 1):
            return "closed"
    return roles[_open_index(anchor, block_start, flap_number, len(roles))]


def _flap_cache(rig):
    # Generated shapes already in the shot, by what they were fitted from.
    cache = {"next": next_free_slot(rig)}
    for o in bpy.data.objects:
        if o.parent == rig and o.get("flap_cache_key"):
            cache.setdefault(o["flap_cache_key"], int(o["mouth_slot"]))
    return cache


def _variant_slot(rig, anchor, role, points, bank, intensity, cache, created):
    """Slot showing this fitted shape, reusing a matching one or building it."""
    parent = (
        rig.matrix_world
        @ rig.pose.bones["mouth"].matrix
        @ Matrix.Translation((0, rig.pose.bones["mouth"].length, 0))
    )
    signature = {
        "anchor": anchor,
        "role": role,
        "bank": bank,
        "intensity": round(float(intensity), 5),
        "points": [[round(c, 6) for c in (parent.inverted() @ p)] for p in points],
    }
    cache_key = hashlib.sha256(
        json.dumps(signature, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    if cache_key in cache:
        return cache[cache_key]
    slot = cache["next"]
    cache["next"] += 1
    part = make_clay_mouth(
        rig,
        points,
        slot,
        False,
        smoothing=0,
        closed_loop=bank[role]["closed_loop"],
        activate=False,
        reset_profile=False,
    )
    family = [o for o in (part, part.get("rim_object")) if o is not None]
    for o in family:
        o["flap_generated"] = True
        o["flap_anchor_slot"] = anchor
        o["flap_role"] = role
        o["flap_cache_key"] = cache_key
    cache[cache_key] = slot
    created.extend(family)
    return slot


def build_anchored_range(
    rig, start, end, speed=2, anchor_every=3, ending="ANCHOR", intensity=1.0, closed_every=0
):
    if rig.library:
        raise ValueError(LINKED)
    if rig.get("anchored_flaps_version") != 1:
        raise ValueError("Set up the mouth on this rig first.")
    bank = generic_flaps(rig)
    roles = [k for k, _, _ in FLAP_ROLES if k != "closed" and k in bank]
    if len(roles) < 2:
        raise ValueError(NEED_FLAPS)
    if ending == "CLOSE" and "closed" not in bank:
        raise ValueError("Draw the Closed line first.")
    if end - start < 5:
        raise ValueError("Use a range of at least six frames.")
    if "closed" not in bank:
        closed_every = 0
    _open_sequences.clear()
    scene = bpy.context.scene
    old_frame = scene.frame_current
    old_enabled = rig["flap_enabled"]
    old_slot = rig["flap_slot"]
    created = []
    try:
        anchors, slow_sample = _drawn_slots(rig, start, end, scene)
        first = {}
        for frame, slot in anchors.items():
            first.setdefault(slot, frame)
        for anchor, frame in first.items():
            scene.frame_set(frame)
            mouth_world_outline(rig, anchor)  # preflight once per distinct drawing
        sequence = anchored_sequence(anchors, start, end, speed, anchor_every, ending)
        needed = {anchor: set() for anchor in first}
        for frame, (anchor, role, step, block) in sequence.items():
            if role == "closed":
                needed[anchor].add("closed")
            elif role == "flap":
                needed[anchor].add(flap_role(step, anchor, roles, anchor_every, closed_every, block))
        families = {}
        cache = _flap_cache(rig)
        for anchor, frame in first.items():
            scene.frame_set(frame)
            fitted = fit_flap_points(rig, anchor, bank, intensity)
            families[anchor] = {}
            for role, points in fitted.items():
                if role in needed[anchor]:
                    families[anchor][role] = _variant_slot(
                        rig, anchor, role, points, bank, intensity, cache, created
                    )
        choices = {}
        last = None
        for frame, (anchor, role, step, block) in sequence.items():
            if role == "anchor":
                slot = anchor
            elif role == "closed":
                slot = families[anchor]["closed"]
            else:
                slot = families[anchor][flap_role(step, anchor, roles, anchor_every, closed_every, block)]
            if slot != last:
                choices[frame] = slot
                last = slot
        # Preserve original drawn mouth keys; only the new playback track is baked.
        # Before the phrase, keep whatever the animation already did there (not the
        # value at whichever frame Generate was pressed on); off if nothing is keyed.
        enabled_curve = next((f for f in curves(rig) if f.data_path == '["flap_enabled"]'), None)
        before = (
            int(round(enabled_curve.evaluate(start - 1)))
            if enabled_curve and len(enabled_curve.keyframe_points)
            else 0
        )
        events = {start - 1: before, **{frame: 1 for frame in choices}}
        # A permanent off key before the scene starts, so deleting a phrase's first
        # keys can never leave flaps switched on from frame 1.
        first = scene.frame_start - 1
        if first < start - 1 and not (
            enabled_curve and any(k.co.x <= first for k in enabled_curve.keyframe_points)
        ):
            events[first] = 0
        set_keys_batched(rig, "flap_enabled", events, start, end + 1)
        set_keys_batched(rig, "flap_slot", choices, start, end)
        stop_old_talk_loop(rig, end + 1)
        if ending == "ANCHOR":
            set_key(rig, rig, '["flap_enabled"]', 0, end + 1, True)
        else:
            set_key(rig, rig, '["flap_enabled"]', 1, end + 1, True)
            next_pose = min(
                (
                    int(k.co.x)
                    for f in curves(rig)
                    if f.data_path == '["mouth_shape"]'
                    for k in f.keyframe_points
                    if k.co.x > end
                ),
                default=None,
            )
            if next_pose is not None:
                set_key(rig, rig, '["flap_enabled"]', 0, next_pose, True)
        return {
            "anchors": len(families),
            "variants": sum(len(v) for v in families.values()),
            "keys": len(choices),
            "families": families,
            "fast_sample": not slow_sample,
        }
    except Exception:
        # Retain failed-generation artwork for recovery, but never leave it visible.
        for o in created:
            o.hide_viewport = True
            o.hide_render = True
        rig["flap_enabled"] = old_enabled
        rig["flap_slot"] = old_slot
        raise
    finally:
        scene.frame_set(old_frame)
        rig.update_tag()
        bpy.context.view_layer.update()


class MOUTHFLAPS_OT_close_mouth(bpy.types.Operator):
    bl_idname = "mouthflaps.close_mouth"
    bl_label = "Close the mouth here"
    bl_options = {"REGISTER", "UNDO"}
    bl_description = "Show the character's Closed line, fitted to the drawn mouth at this frame. Inside a generated phrase it lasts until the next flap; elsewhere it stays shut until the next Mouth slot key or phrase"

    def execute(self, context):
        rig = active_rig(context)
        if not rig or rig.library:
            self.report({"ERROR"}, "Select or pin an editable character rig.")
            return {"CANCELLED"}
        if rig.get("anchored_flaps_version") != 1:
            self.report({"ERROR"}, "Set up the mouth on this rig first.")
            return {"CANCELLED"}
        bank = generic_flaps(rig)
        if "closed" not in bank:
            self.report({"ERROR"}, "Draw the Closed line first.")
            return {"CANCELLED"}
        scene = context.scene
        frame = scene.frame_current
        intensity = scene.mouthflaps.opening
        # Fit to the drawn mouth on screen. Inside a phrase that is the mouth the
        # phrase was generated from, even if the Mouth slot key changed since.
        er = rig.evaluated_get(context.evaluated_depsgraph_get())
        anchor = _drawn_slots(rig, frame, frame, scene)[0][frame]
        if er.get("flap_enabled", 0) > 0.5:
            # Skip closed lines: an earlier Close here may have been fitted to another mouth.
            parts = {}
            for o in bpy.data.objects:
                if o.parent == rig and o.get("mouth_slot") is not None:
                    parts.setdefault(int(o["mouth_slot"]), o)
            keys = sorted(
                (k.co.x, int(round(k.co.y)))
                for f in curves(rig)
                if f.data_path == '["flap_slot"]'
                for k in f.keyframe_points
                if k.co.x <= frame
            )
            for _, slot in reversed(keys):
                part = parts.get(slot)
                if part is None or part.get("flap_role") == "closed":
                    continue
                anchor = int(part["flap_anchor_slot"]) if part.get("flap_generated") else slot
                break
        created = []
        try:
            points = fit_flap_points(rig, anchor, bank, intensity)["closed"]
            slot = _variant_slot(rig, anchor, "closed", points, bank, intensity, _flap_cache(rig), created)
        except Exception as error:
            for o in created:
                o.hide_viewport = True
                o.hide_render = True
            self.report({"ERROR"}, str(error))
            return {"CANCELLED"}

        def next_key(path):
            return min(
                (
                    k.co.x
                    for f in curves(rig)
                    if f.data_path == path
                    for k in f.keyframe_points
                    if k.co.x > frame
                ),
                default=None,
            )

        next_flap = next_key('["flap_enabled"]')
        next_pose = next_key('["mouth_shape"]')
        set_key(rig, rig, '["flap_slot"]', slot, frame, True)
        set_key(rig, rig, '["flap_enabled"]', 1, frame, True)
        stop_old_talk_loop(rig, frame)
        # Outside a phrase, open again on the next drawn-mouth key.
        if next_pose is not None and (next_flap is None or next_pose < next_flap):
            set_key(rig, rig, '["flap_enabled"]', 0, int(next_pose), True)
        rig.update_tag()
        scene.frame_set(frame)
        return {"FINISHED"}


class MOUTHFLAPS_OT_anchor_only(bpy.types.Operator):
    bl_idname = "mouthflaps.anchor_only"
    bl_label = "Stop flaps here"
    bl_options = {"REGISTER", "UNDO"}
    bl_description = "Turn generated flaps off from this frame so the drawn mouth (Mouth slot) shows. Lasts until the next generated phrase starts. Regenerating a phrase that contains this key removes it"

    def execute(self, context):
        rig = active_rig(context)
        if not rig or "flap_enabled" not in rig:
            return {"CANCELLED"}
        frame = context.scene.frame_current
        set_key(rig, rig, '["flap_enabled"]', 0, frame, True)
        stop_old_talk_loop(rig, frame)
        # Flaps are keyed on at every shape change; drop the rest of this phrase's on keys.
        for fc in curves(rig):
            if fc.data_path != '["flap_enabled"]':
                continue
            later = sorted((k for k in fc.keyframe_points if k.co.x > frame), key=lambda k: k.co.x)
            doomed = []
            for k in later:
                if k.co.y < 0.5:
                    break
                doomed.append(k.co.x)
            for x in doomed:
                fc.keyframe_points.remove(next(k for k in fc.keyframe_points if k.co.x == x))
            fc.update()
        rig.update_tag()
        return {"FINISHED"}


def hide_mouths_for_generic_drawing(rig, view_layer):
    """Temporarily blank the face without touching artwork or animation."""
    states = []
    for obj in view_layer.objects:
        if obj.parent == rig and obj.get("mouth_slot") is not None:
            states.append((obj, obj.hide_get(view_layer=view_layer)))
    try:
        for obj, _ in states:
            obj.hide_set(True, view_layer=view_layer)
    except Exception:
        restore_drawing_mouths(states, view_layer)
        raise
    return states


def restore_drawing_mouths(states, view_layer):
    for obj, hidden in states:
        try:
            obj.hide_set(hidden, view_layer=view_layer)
        except ReferenceError:
            pass  # An object can have been removed by undo.


class MOUTHFLAPS_OT_draw_mouth(bpy.types.Operator):
    bl_idname = "mouthflaps.draw_mouth"
    bl_label = "Draw clay mouth"
    bl_options = {"REGISTER", "UNDO"}
    replace: BoolProperty(name="Replace current mouth slot", default=True)
    generic_role: StringProperty(default="")
    # Viewport navigation keeps working while the tool is waiting for the next stroke.
    NAVIGATION = {
        "MIDDLEMOUSE",
        "WHEELUPMOUSE",
        "WHEELDOWNMOUSE",
        "TRACKPADPAN",
        "TRACKPADZOOM",
        "MOUSEROTATE",
        "MOUSESMARTZOOM",
        "NDOF_MOTION",
    }

    def invoke(self, context, event):
        rig = active_rig(context)
        if not rig or rig.library:
            self.report(
                {"ERROR"}, "Set up the mouth on a rig first. If it is linked, make a library override."
            )
            return {"CANCELLED"}
        if self.generic_role and _is_shot(rig):
            self.report({"ERROR"}, "Draw talking shapes in the character's own file, not a linked copy.")
            return {"CANCELLED"}
        if context.area.type != "VIEW_3D":
            return {"CANCELLED"}
        self.rig = rig
        self.points = []
        self.screen_points = []
        self.drawing = False
        self.made = 0
        self.last_preview_points = []
        self.region = next(r for r in context.area.regions if r.type == "WINDOW")
        self.rv3d = context.space_data.region_3d
        self.area = context.area
        self.home_area = context.area
        self.hidden_mouths = []
        self.drawing_view_layer = context.view_layer
        self.handle = None
        try:
            if self.generic_role:
                self.hidden_mouths = hide_mouths_for_generic_drawing(rig, self.drawing_view_layer)
            self.handle = bpy.types.SpaceView3D.draw_handler_add(
                self.draw_outline, (), "WINDOW", "POST_PIXEL"
            )
            self.header(context)
            context.window_manager.modal_handler_add(self)
        except Exception:
            self.finish()
            raise
        return {"RUNNING_MODAL"}

    def header(self, context, note=""):
        wm = context.window_manager
        if self.generic_role:
            label = dict((r[0], r[1]) for r in FLAP_ROLES)[self.generic_role]
            self.home_area.header_text_set(
                f"{note}Talking shape: {label}. Draw over the face. ESC / right-click: finish."
            )
            return
        kind = "CLOSED mouth: draw a line" if wm.mouthflaps_line else "OPEN mouth: draw an outline"
        slot = "replacing current slot" if self.replace else "each stroke makes a new slot"
        more = "  |  ESC / right-click: done" if wm.mouthflaps_keep_drawing else "  |  ESC cancels"
        self.home_area.header_text_set(f"{note}{kind} ({slot})  |  C: switch open/closed{more}")

    def draw_outline(self):
        # The handler runs in every 3D view; only draw the stroke in the one it's drawn in.
        if (
            self.generic_role
            and self.last_preview_points
            and not self.drawing
            and bpy.context.region == self.region
        ):
            from bpy_extras.view3d_utils import location_3d_to_region_2d

            self.screen_points = [
                tuple(q)
                for p in self.last_preview_points
                if (q := location_3d_to_region_2d(self.region, bpy.context.space_data.region_3d, p))
                is not None
            ]
        if len(self.screen_points) < 2 or bpy.context.region != self.region:
            return
        import gpu
        from gpu_extras.batch import batch_for_shader

        shader = gpu.shader.from_builtin("UNIFORM_COLOR")
        batch = batch_for_shader(shader, "LINE_STRIP", {"pos": self.screen_points})
        shader.bind()
        shader.uniform_float("color", (1.0, 0.5, 0.05, 1.0))
        batch.draw(shader)

    def finish(self):
        restore_drawing_mouths(self.hidden_mouths, self.drawing_view_layer)
        self.hidden_mouths = []
        if self.handle is not None:
            bpy.types.SpaceView3D.draw_handler_remove(self.handle, "WINDOW")
            self.handle = None
        self.home_area.header_text_set(None)
        for a in bpy.context.screen.areas if bpy.context.screen else []:
            if a.type == "VIEW_3D":
                a.tag_redraw()

    def cancel(self, context):
        self.finish()

    def view_under_mouse(self, context, event):
        """The 3D view the mouse is over. Each view needs its own projection: using the
        view the tool was started from put strokes drawn in another view in the wrong place."""
        for a in context.screen.areas:
            if a.type != "VIEW_3D":
                continue
            for r in a.regions:
                if (
                    r.type == "WINDOW"
                    and r.x <= event.mouse_x < r.x + r.width
                    and r.y <= event.mouse_y < r.y + r.height
                ):
                    return a, r
        return None, None

    def modal(self, context, event):
        from bpy_extras import view3d_utils

        wm = context.window_manager
        if event.type in {"ESC", "RIGHTMOUSE"} and event.value == "PRESS":
            self.finish()
            return {"FINISHED"} if self.made else {"CANCELLED"}
        if not self.drawing and event.type in self.NAVIGATION:
            return {"PASS_THROUGH"}
        if event.type == "C" and event.value == "PRESS" and not self.drawing:
            wm.mouthflaps_line = not wm.mouthflaps_line
            self.header(context)
            return {"RUNNING_MODAL"}
        if event.type == "LEFTMOUSE" and event.value == "PRESS":
            area, region = self.view_under_mouse(context, event)
            if area is None:
                return {"PASS_THROUGH"}  # e.g. clicking sidebar toggles
            self.area = area
            self.region = region
            self.rv3d = area.spaces.active.region_3d
            self.drawing = True
            self.points = []
            self.screen_points = []
        if self.drawing and event.type in {"LEFTMOUSE", "MOUSEMOVE"}:
            xy = (event.mouse_x - self.region.x, event.mouse_y - self.region.y)
            depth = self.rig.matrix_world @ self.rig.pose.bones["mouth"].head
            p = view3d_utils.region_2d_to_location_3d(self.region, self.rv3d, xy, depth)
            if not self.points or (p - self.points[-1]).length > 0.0007 * float(
                self.rig.get("mouth_thickness", 1.0)
            ):
                self.points.append(p.copy())
                self.screen_points.append(xy)
                self.area.tag_redraw()
        if event.type == "LEFTMOUSE" and event.value == "RELEASE" and self.drawing:
            self.drawing = False
            note = ""
            try:
                if self.generic_role:
                    save_generic_flap(self.rig, self.points, self.generic_role)
                    self.made += 1
                    self.last_preview_points = smooth_outline(
                        self.points,
                        1.5,
                        128 if self.generic_role != "closed" else 64,
                        self.generic_role != "closed",
                    )
                    msg = f"Talking shape {self.generic_role} saved. Mouth slots are unchanged."
                    self.report({"INFO"}, msg)
                    note = msg + "  "
                else:
                    current = int(self.rig.get("mouth_shape", 0))
                    slot = (
                        current if self.replace and current > 0 else next_free_slot(self.rig)
                    )  # slot 0 stays blank
                    made = make_clay_mouth(
                        self.rig, self.points, slot, self.replace, closed_loop=not wm.mouthflaps_line
                    )
                    self.made += 1
                    slot = made["mouth_slot"]
                    where = " (in this shot file)" if _is_shot(self.rig) else ""
                    warn = made.get("slot_warning", "")
                    frame = context.scene.frame_current
                    msg = f"Mouth saved in slot {slot}{where}, keyed on frame {frame}{warn}"
                    self.report({"WARNING"} if warn else {"INFO"}, msg)
                    note = f"Saved slot {slot}, keyed frame {frame}.  "
            except Exception as e:
                self.report({"ERROR"}, str(e))
                note = "Try again: " + str(e) + "  "
            self.points = []
            self.screen_points = []
            self.area.tag_redraw()
            if not wm.mouthflaps_keep_drawing:
                self.finish()
                return {"FINISHED"} if self.made else {"CANCELLED"}
            if self.made:
                # Undo snapshots must contain the normal visibility, not the
                # temporary blank canvas used during this modal operation.
                restore_drawing_mouths(self.hidden_mouths, self.drawing_view_layer)
                try:
                    bpy.ops.ed.undo_push(message="Draw mouth")
                finally:
                    if self.generic_role:
                        self.hidden_mouths = hide_mouths_for_generic_drawing(
                            self.rig, self.drawing_view_layer
                        )
            self.header(context, note)
        return {"RUNNING_MODAL"}


class MOUTHFLAPS_PG_talk_settings(bpy.types.PropertyGroup):
    speed: IntProperty(
        name="Frames per mouth shape",
        description="How long each flap is held. Lower is faster talking",
        default=2,
        min=1,
        max=12,
    )
    anchor_every: IntProperty(
        name="Flaps between drawn mouths",
        description="How many flaps play before returning to the drawn mouth (Mouth slot) for one beat",
        default=3,
        min=1,
        max=10,
    )
    closed_every: IntProperty(
        name="Closed mouth about 1 in",
        description="Roughly 1 in this many flaps uses the Closed line, at random spacing, suggesting m/p/b sounds. Higher is rarer; 0 turns it off. Needs the Closed line talking shape",
        default=6,
        min=0,
        max=30,
    )
    opening: FloatProperty(
        name="Opening size",
        description="How wide the flaps open, relative to the drawn mouth",
        default=1.0,
        min=0.25,
        max=2.0,
    )
    ending: EnumProperty(
        name="Phrase ending",
        items=[
            ("ANCHOR", "Hold the drawn mouth", "End each phrase on the drawn mouth (Mouth slot)"),
            (
                "CLOSE",
                "Close the mouth",
                "End on the drawn mouth, then shut it with the Closed line until the next Mouth slot key or phrase",
            ),
        ],
        default="ANCHOR",
    )


class DrawMouthsPanel:
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Mouths"


class VIEW3D_PT_mouthflaps(DrawMouthsPanel, bpy.types.Panel):
    bl_label = "Draw Mouths"
    bl_idname = "VIEW3D_PT_mouthflaps"

    def draw(self, context):
        l = self.layout
        r = active_rig(context)
        l.prop(context.window_manager, "mouthflaps_pinned_rig", text="Pin rig")
        if not r:
            l.label(text="Select face mesh, shift-select rig,")
            l.label(text="3D cursor on the mouth, then:")
            l.operator("mouthflaps.setup", icon="ADD")
            return
        l.label(text=r.name, icon="ARMATURE_DATA")
        if r.library:
            l.label(text="Make a library override to draw mouths.", icon="ERROR")
            return
        wm = context.window_manager
        l.prop(r, '["mouth_shape"]', text="Mouth slot")
        col = l.column(align=True)
        col.operator("mouthflaps.draw_mouth", text="Draw new mouth", icon="GREASEPENCIL").replace = False
        col.operator("mouthflaps.draw_mouth", text="Redraw this slot").replace = True
        col.operator("mouthflaps.smooth_mouth", text="Smooth this mouth")
        l.prop(wm, "mouthflaps_line")
        l.prop(wm, "mouthflaps_keep_drawing")
        if "mouth_thickness" in r:
            l.prop(r, '["mouth_thickness"]', text="Thickness (new mouths)")


class VIEW3D_PT_mouthflaps_shapes(DrawMouthsPanel, bpy.types.Panel):
    bl_label = "Talking shapes"
    bl_parent_id = "VIEW3D_PT_mouthflaps"
    bl_options = {"DEFAULT_CLOSED"}

    @classmethod
    def poll(cls, context):
        return active_rig(context) is not None

    def draw(self, context):
        r = active_rig(context)
        bank = generic_flaps(r)
        col = self.layout.column(align=True)
        if _is_shot(r):
            col.label(text="From the character's own file", icon="LINKED")
        col.enabled = not _is_shot(r)
        # The named shapes, everything drawn so far, and one empty extra.
        extras = [x for x in FLAP_ROLES[5:] if x[0] not in bank][:1]
        for role, label, _ in FLAP_ROLES:
            if role not in bank and role.startswith("extra_") and role != (extras[0][0] if extras else None):
                continue
            op = col.operator(
                "mouthflaps.draw_mouth", text=label, icon="CHECKMARK" if role in bank else "GREASEPENCIL"
            )
            op.generic_role = role
            op.replace = False


class VIEW3D_PT_mouthflaps_talk(DrawMouthsPanel, bpy.types.Panel):
    bl_label = "Talking"
    bl_parent_id = "VIEW3D_PT_mouthflaps"

    @classmethod
    def poll(cls, context):
        return active_rig(context) is not None

    def draw(self, context):
        box = self.layout
        r = active_rig(context)
        row = box.row(align=True)
        row.operator("mouthflaps.talk", text="Talk ON", icon="REC").on = True
        row.operator("mouthflaps.talk", text="Talk OFF", icon="PAUSE").on = False
        pending = json.loads(r.get("_custom_flap_pending_json", "[]"))
        active = r.get("_custom_flap_phrase_start")
        if active is not None:
            box.label(text=f"Marking phrase from frame {int(active)}…")
        for i, item in enumerate(pending):
            box.label(text=f'{i+1}: {item["start"]}–{item["end"]}')
        row = box.row(align=True)
        row.enabled = bool(pending) or active is not None
        row.operator(
            "mouthflaps.generate_queued_flaps", text=f"Generate queued phrases ({len(pending)})", icon="PLAY"
        )
        row.operator("mouthflaps.clear_queued_flaps", text="", icon="X")
        row = box.row(align=True)
        row.operator("mouthflaps.close_mouth", text="Close the mouth", icon="REMOVE")
        row.operator("mouthflaps.anchor_only", text="Stop flaps here", icon="CANCEL")
        settings = context.scene.mouthflaps
        col = box.column(align=True)
        col.prop(settings, "speed")
        col.prop(settings, "anchor_every")
        col.prop(settings, "closed_every")
        col.prop(settings, "opening", slider=True)
        box.prop(settings, "ending", text="End")


CLASSES = (
    MOUTHFLAPS_OT_setup,
    MOUTHFLAPS_OT_talk,
    MOUTHFLAPS_OT_generate_queued_flaps,
    MOUTHFLAPS_OT_clear_queued_flaps,
    MOUTHFLAPS_OT_smooth_mouth,
    MOUTHFLAPS_OT_close_mouth,
    MOUTHFLAPS_OT_anchor_only,
    MOUTHFLAPS_OT_draw_mouth,
    MOUTHFLAPS_PG_talk_settings,
    VIEW3D_PT_mouthflaps,
    VIEW3D_PT_mouthflaps_shapes,
    VIEW3D_PT_mouthflaps_talk,
)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    wm = bpy.types.WindowManager
    wm.mouthflaps_line = BoolProperty(
        name="Closed mouth (draw a line)",
        description="Draw a shut mouth as one rounded black line instead of a filled outline. Press C while drawing to switch",
        default=False,
    )
    wm.mouthflaps_keep_drawing = BoolProperty(
        name="Keep drawing",
        description="Stay in drawing mode after each stroke so you can try again straight away. ESC or right-click to stop",
        default=True,
    )
    wm.mouthflaps_pinned_rig = PointerProperty(
        type=bpy.types.Object, name="Pinned character", poll=lambda self, o: is_mouth_rig(o)
    )
    bpy.types.Scene.mouthflaps = PointerProperty(type=MOUTHFLAPS_PG_talk_settings)


def unregister():
    del bpy.types.Scene.mouthflaps
    for n in ("mouthflaps_line", "mouthflaps_keep_drawing", "mouthflaps_pinned_rig"):
        delattr(bpy.types.WindowManager, n)
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
