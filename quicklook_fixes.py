"""Các bước chỉnh scene Blender trước khi export USDZ để hiển thị đúng trên iOS Quick Look (RealityKit)."""
import math

import bmesh
import bpy
import numpy as np

# Tham số import glTF.
GLTF_IMPORT_OPTIONS = {
    # Dùng rest pose (TRS của các node) làm bind pose cho skin.
    # Mặc định Blender "đoán" bind pose từ inverseBindMatrices; với model convert từ FBX
    # (Sketchfab...) bind pose đó lệch rất xa rest pose. Chuẩn USD vẫn đúng nhưng RealityKit
    # skin sai -> model bay đi chỗ khác / phình to hàng km -> "vô hình" trong Quick Look.
    "guess_original_bind_pose": False,
    # Không tạo object Icosphere làm hình dạng hiển thị cho bone.
    "disable_bone_shape": True,
}

_VERTEX_COLOR_NODE_TYPES = {"VERTEX_COLOR", "ATTRIBUTE"}
_BAKE_UV_NAME = "BakeUV"


def _principled(mat):
    if not mat or not mat.use_nodes or not mat.node_tree:
        return None
    return next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)


def _base_color_uses_vertex_color(mat) -> bool:
    """Base Color của material có phụ thuộc Color Attribute (vertex color) không."""
    bsdf = _principled(mat)
    if not bsdf or not bsdf.inputs["Base Color"].is_linked:
        return False
    stack = [bsdf.inputs["Base Color"].links[0].from_node]
    seen = set()
    while stack:
        node = stack.pop()
        if node.name in seen:
            continue
        seen.add(node.name)
        if node.type in _VERTEX_COLOR_NODE_TYPES:
            return True
        for sock in node.inputs:
            for link in sock.links:
                stack.append(link.from_node)
    return False


def _bake_size(mesh) -> int:
    return 1024 if len(mesh.polygons) < 20000 else 2048


def _loop_positions(mesh):
    co = np.empty(len(mesh.vertices) * 3, dtype=np.float64)
    mesh.vertices.foreach_get("co", co)
    loop_vert = np.empty(len(mesh.loops), dtype=np.int64)
    mesh.loops.foreach_get("vertex_index", loop_vert)
    return co.reshape(-1, 3)[loop_vert]


def _smart_project(obj, uv_name):
    """Smart UV Project vào UV layer uv_name của obj."""
    mesh = obj.data
    mesh.uv_layers.active = mesh.uv_layers[uv_name]
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.reveal()
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=0.002)
    bpy.ops.object.mode_set(mode="OBJECT")


def _welded_unwrap(obj, scene):
    """Unwrap trên bản sao đã gộp các đỉnh trùng vị trí, trả về UV theo từng corner (hoặc None).

    Mesh từ glTF thường bị tách đỉnh theo từng tam giác (do normal/vertex color per-corner);
    unwrap trực tiếp sẽ ra hàng chục nghìn island li ti -> texture bake bị nhiễu, lẫn viền đen.
    Thứ tự face/corner của bản sao giữ nguyên nên UV chép ngược lại được 1-1.
    """
    src = obj.data
    src_pos = _loop_positions(src)
    size = float(np.ptp(src_pos, axis=0).max()) if len(src_pos) else 0.0

    tmp_mesh = bpy.data.meshes.new("_uv_weld")
    bm = bmesh.new()
    try:
        bm.from_mesh(src)
        bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=max(size * 1e-6, 1e-9))
        bm.to_mesh(tmp_mesh)
    finally:
        bm.free()

    tmp_obj = None
    try:
        if len(tmp_mesh.polygons) != len(src.polygons) or len(tmp_mesh.loops) != len(src.loops):
            return None
        if not np.allclose(_loop_positions(tmp_mesh), src_pos, atol=max(size * 1e-5, 1e-8)):
            return None
        tmp_mesh.uv_layers.new(name=_BAKE_UV_NAME)
        tmp_obj = bpy.data.objects.new("_uv_weld", tmp_mesh)
        scene.collection.objects.link(tmp_obj)
        _smart_project(tmp_obj, _BAKE_UV_NAME)
        uvs = np.empty(len(tmp_mesh.loops) * 2, dtype=np.float32)
        tmp_mesh.uv_layers[_BAKE_UV_NAME].data.foreach_get("uv", uvs)
        return uvs
    finally:
        if tmp_obj is not None:
            bpy.data.objects.remove(tmp_obj)
        bpy.data.meshes.remove(tmp_mesh)


def _add_bake_uv(obj, scene):
    """Tạo UV map riêng để bake (giữ nguyên UV cũ cho các texture khác)."""
    # Chỉ giữ tên: đổi mode (edit/object) cấp phát lại layer, tham chiếu Python cũ sẽ không còn hợp lệ.
    mesh = obj.data
    prev_active = mesh.uv_layers.active.name if mesh.uv_layers.active else None
    uvs = _welded_unwrap(obj, scene)
    uv_name = mesh.uv_layers.new(name=_BAKE_UV_NAME).name
    if uvs is not None:
        mesh.uv_layers[uv_name].data.foreach_set("uv", uvs)
    else:
        _smart_project(obj, uv_name)

    if prev_active is not None:
        mesh.uv_layers.active = mesh.uv_layers[prev_active]
    return uv_name


def bake_vertex_colors_to_textures(scene):
    """Quick Look không hỗ trợ vertex color -> bake màu Base Color (vertex color x factor) ra texture."""
    prev_engine = scene.render.engine
    try:
        _bake_vertex_colors(scene)
    finally:
        scene.render.engine = prev_engine


def _bake_vertex_colors(scene):
    meshes_done = set()
    for obj in list(scene.objects):
        if obj.type != "MESH" or obj.data in meshes_done:
            continue
        mesh = obj.data
        if not mesh.color_attributes:
            continue
        slots = [s for s in obj.material_slots if s.material]
        if not any(_base_color_uses_vertex_color(s.material) for s in slots):
            continue
        meshes_done.add(mesh)

        # Material riêng cho mesh này (tránh ảnh hưởng mesh khác dùng chung material).
        for slot in slots:
            slot.material = slot.material.copy()

        uv_name = _add_bake_uv(obj, scene)
        size = _bake_size(mesh)
        image = bpy.data.images.new(f"{obj.name}_basecolor", width=size, height=size, alpha=False)

        # Chuẩn bị: mọi material có node Image active trỏ vào ảnh bake;
        # material cần bake thì nối Base Color -> Emission để bake EMIT ra đúng màu.
        restore = []
        for slot in slots:
            mat = slot.material
            nt = mat.node_tree
            img_node = nt.nodes.new("ShaderNodeTexImage")
            img_node.image = image
            nt.nodes.active = img_node
            out = next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL" and n.is_active_output), None) \
                or next((n for n in nt.nodes if n.type == "OUTPUT_MATERIAL"), None)
            if not _base_color_uses_vertex_color(mat) or out is None:
                restore.append((mat, img_node, None, None, None))
                continue
            bsdf = _principled(mat)
            color_src = bsdf.inputs["Base Color"].links[0].from_socket
            old_surface = out.inputs["Surface"].links[0].from_socket if out.inputs["Surface"].is_linked else None
            emit = nt.nodes.new("ShaderNodeEmission")
            emit.inputs["Strength"].default_value = 1.0
            nt.links.new(color_src, emit.inputs["Color"])
            nt.links.new(emit.outputs["Emission"], out.inputs["Surface"])
            restore.append((mat, img_node, emit, out, old_surface))

        scene.render.engine = "CYCLES"
        scene.cycles.device = "CPU"
        scene.cycles.samples = 1  # bake EMIT không cần nhiều sample
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        bpy.ops.object.bake(type="EMIT", uv_layer=uv_name, margin=16, use_clear=True)
        image.pack()

        for mat, img_node, emit, out, old_surface in restore:
            nt = mat.node_tree
            if emit is None:
                nt.nodes.remove(img_node)
                continue
            nt.nodes.remove(emit)
            if old_surface is not None:
                nt.links.new(old_surface, out.inputs["Surface"])
            uv_node = nt.nodes.new("ShaderNodeUVMap")
            uv_node.uv_map = uv_name
            nt.links.new(uv_node.outputs["UV"], img_node.inputs["Vector"])
            nt.links.new(img_node.outputs["Color"], _principled(mat).inputs["Base Color"])


def place_on_ground(scene, max_size=None):
    """Đưa tâm model về gốc toạ độ (X/Y) và đáy model nằm trên mặt đất (Z=0).

    AR Quick Look đặt gốc toạ độ của file lên mặt phẳng phát hiện được; model nằm lệch xa
    gốc (vd. cách 26 m, chìm dưới sàn 13 m) sẽ không thấy đâu.

    max_size (mét): nếu cạnh dài nhất của model lớn hơn giá trị này thì thu nhỏ đều về đúng
    max_size (AR Quick Look hiển thị theo kích thước thật). Model nhỏ hơn giữ nguyên.
    """
    scene.frame_set(scene.frame_start)
    depsgraph = bpy.context.evaluated_depsgraph_get()
    mins, maxs = [], []
    for obj in scene.objects:
        if obj.type != "MESH" or not obj.visible_get():
            continue
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        try:
            if not mesh.vertices:
                continue
            co = np.empty(len(mesh.vertices) * 3, dtype=np.float64)
            mesh.vertices.foreach_get("co", co)
            co = co.reshape(-1, 3)
            mat = np.array(evaluated.matrix_world)
            world = co @ mat[:3, :3].T + mat[:3, 3]
            mins.append(world.min(axis=0))
            maxs.append(world.max(axis=0))
        finally:
            evaluated.to_mesh_clear()
    if not mins:
        return

    bb_min = np.min(mins, axis=0)
    bb_max = np.max(maxs, axis=0)
    offset = np.array([-(bb_min[0] + bb_max[0]) / 2, -(bb_min[1] + bb_max[1]) / 2, -bb_min[2]])
    longest = float((bb_max - bb_min).max())
    scale = 1.0
    if max_size and longest > max_size:
        scale = max_size / longest
    if np.abs(offset).max() < 1e-6 and scale == 1.0:
        return

    # Thêm 1 Empty cha chứa offset/scale thay vì sửa từng object (object có thể đang có animation).
    # Ma trận của Empty = T(scale * offset) * S(scale) -> điểm p thành scale * (p + offset).
    roots = [o for o in scene.objects if o.parent is None]
    placement = bpy.data.objects.new("placement", None)
    scene.collection.objects.link(placement)
    placement.location = tuple(offset * scale)
    placement.scale = (scale, scale, scale)
    for obj in roots:
        obj.parent = placement  # matrix_parent_inverse = identity -> áp đúng transform trên


def prepare_scene_for_quicklook(scene=None, max_size=None):
    scene = scene or bpy.context.scene
    bake_vertex_colors_to_textures(scene)
    place_on_ground(scene, max_size=max_size)
