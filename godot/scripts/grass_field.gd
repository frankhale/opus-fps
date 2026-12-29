class_name GrassField
## Grass carpeting a level's grassy ground: clumps of grass (assets/scenery/grass_patch.glb)
## about every SPACING meters (jittered, turned at random and SIZE times their real size),
## scattered the same way every time for a seed, in square MultiMesh chunks CHUNK meters
## across that are each drawn only within RANGE meters, where the grass
## material has sunk them into the ground anyway. Used by the island and the hub.
## To keep thousands of clumps cheap to draw, the clump's mesh is taken apart (_split()):
##  * the dithered tips are drawn apart from the solid rest of the blades, which the GPU can
##    then cull behind each other
##  * only KEEP of the blades are drawn all the way out; the others sink into the ground
##    sooner (over THIN meters), where the grass is too dense to tell

const MODEL := "res://assets/scenery/grass_patch.glb"
const BODY_SHADER := preload("res://materials/grass_body.gdshader")
const SPACING := 0.7
const SIZE := Vector2(1.2, 1.7)
const CHUNK := 12.0
const RANGE := 45.0
## Share of a clump's blades drawn all the way out, and the distances over which the rest sink.
const KEEP := 0.5
const THIN := Vector2(14.0, 26.0)
## The distant meadow (hub): tufts about 3 times the size, one every 2.5 m, in 60 m chunks,
## each drawn up to 300 m off.
const FAR_MEADOW := {"spacing": 2.5, "size": Vector2(3.0, 4.5), "chunk": 60.0, "range": 300.0,
	"thin": Vector2(70.0, 110.0)}


## Grass over `area` (an x/z rectangle), scattered by `seed`. `ground` gives the ground's
## height at (x, z), or NAN where no grass grows there, and none grows inside `bare`
## (rectangles seen from above, see bare_under()). Returns a node named Grass holding the
## chunks, or null without the grass model.
## `far` (see FAR_MEADOW) makes a distant meadow instead: bigger tufts, further apart, drawn
## from much further off.
static func build(area: Rect2, seed: int, ground: Callable, bare: Array[Rect2] = [], far := {}) -> Node3D:
	var spacing: float = far.get("spacing", SPACING)
	var sizes: Vector2 = far.get("size", SIZE)
	var chunk_size: float = far.get("chunk", CHUNK)
	var range_end: float = far.get("range", RANGE)
	var thin: Vector2 = far.get("thin", THIN)
	if not ResourceLoader.exists(MODEL):
		return null
	var model: Node = (load(MODEL) as PackedScene).instantiate()
	var found := model.find_children("*", "MeshInstance3D", true, false)
	var mesh: Mesh = (found[0] as MeshInstance3D).mesh if found else null
	model.free()
	if mesh == null:
		return null
	var rng := RandomNumberGenerator.new()
	rng.seed = seed
	var chunks := {}  # chunk (x, z) -> the clumps' transforms
	for j in int(area.size.y / spacing):
		for i in int(area.size.x / spacing):
			var x := area.position.x + (i + rng.randf()) * spacing
			var z := area.position.y + (j + rng.randf()) * spacing
			var turn := rng.randf() * TAU
			var size := rng.randf_range(sizes.x, sizes.y)
			var h: float = ground.call(x, z)
			if is_nan(h) or bare.any(func(r: Rect2) -> bool: return r.has_point(Vector2(x, z))):
				continue
			var key := Vector2i(floori(x / chunk_size), floori(z / chunk_size))
			if not chunks.has(key):
				chunks[key] = []
			chunks[key].append(Transform3D(Basis(Vector3.UP, turn).scaled(Vector3.ONE * size), Vector3(x, h - 0.02, z)))
	# The blades drawn all the way out, and those that sink sooner. The far meadow fades out
	# much further off than the material does by itself.
	var layers := _split(mesh)
	if not far.is_empty():
		_set_fade(layers[0], range_end * 0.8, range_end)
	if layers.size() > 1:
		_set_fade(layers[1], thin.x, thin.y)
	var grass := Node3D.new()
	grass.name = "Grass"
	for key: Vector2i in chunks:
		var clumps: Array = chunks[key]
		# All the transforms in one go (setting them one by one is slow by the thousand):
		# each is its basis's rows, each followed by that row's part of the origin.
		var buffer := PackedFloat32Array()
		buffer.resize(clumps.size() * 12)
		for k in clumps.size():
			var t: Transform3D = clumps[k]
			var o := k * 12
			for r in 3:
				buffer[o + r * 4] = t.basis.x[r]
				buffer[o + r * 4 + 1] = t.basis.y[r]
				buffer[o + r * 4 + 2] = t.basis.z[r]
				buffer[o + r * 4 + 3] = t.origin[r]
		for i in layers.size():
			var mm := MultiMesh.new()
			mm.transform_format = MultiMesh.TRANSFORM_3D
			mm.mesh = layers[i]
			mm.instance_count = clumps.size()
			mm.buffer = buffer
			var chunk := MultiMeshInstance3D.new()
			chunk.multimesh = mm
			chunk.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
			if i == 0:
				chunk.visibility_range_end = range_end
				chunk.visibility_range_end_margin = 5.0 if far.is_empty() else 20.0
				chunk.visibility_range_fade_mode = GeometryInstance3D.VISIBILITY_RANGE_FADE_SELF
			else:
				# Measured to the chunk's middle: by here even its nearest corner has sunk.
				chunk.visibility_range_end = thin.y + chunk_size * 0.75
			grass.add_child(chunk)
	return grass


## Takes the clump's mesh apart into layers: KEEP of its blades, then the rest. Each is a mesh
## of up to two surfaces: the solid parts of the blades, with BODY_SHADER, and the tips high
## enough to be dithered, with the clump's own material. Together they look just like the
## original. A mesh without the grass material comes back whole, as the only layer.
static func _split(mesh: Mesh) -> Array[Mesh]:
	var tips := mesh.surface_get_material(0) as ShaderMaterial
	if tips == null:
		return [mesh]
	var body: ShaderMaterial = tips.duplicate()
	body.shader = BODY_SHADER
	var tip_height := _parameter(tips, "blade_height") * (1.0 - _parameter(tips, "tip_fade"))
	var arrays := mesh.surface_get_arrays(0)
	var verts: PackedVector3Array = arrays[Mesh.ARRAY_VERTEX]
	var uvs: PackedVector2Array = arrays[Mesh.ARRAY_TEX_UV]
	var index: PackedInt32Array = arrays[Mesh.ARRAY_INDEX]
	var blades := _blades(verts, index)
	var layers: Array[Mesh] = []
	for layer in 2:
		var solid := PackedInt32Array()
		var dithered := PackedInt32Array()
		for b in blades.size():
			# Spread evenly through the clump.
			var kept := int((b + 1) * KEEP) > int(b * KEEP)
			if kept != (layer == 0):
				continue
			var blade: PackedInt32Array = blades[b]
			for t in range(0, blade.size(), 3):
				var top := maxf(verts[blade[t]].y, maxf(verts[blade[t + 1]].y, verts[blade[t + 2]].y))
				var to := solid if top <= tip_height else dithered
				to.append_array(blade.slice(t, t + 3))
		var out := ArrayMesh.new()
		for part in [[solid, body], [dithered, tips]]:
			if part[0].is_empty():
				continue
			_add_surface(out, verts, uvs, part[0])
			out.surface_set_material(out.get_surface_count() - 1, part[1])
		if out.get_surface_count() > 0:
			layers.append(out)
	return layers


## Adds the triangles `index` of `verts` to `mesh`, with only what the grass shader reads.
static func _add_surface(mesh: ArrayMesh, verts: PackedVector3Array, uvs: PackedVector2Array, index: PackedInt32Array) -> void:
	var moved := {}  # old vertex -> new
	var out_verts := PackedVector3Array()
	var out_uvs := PackedVector2Array()
	var out_index := PackedInt32Array()
	for v in index:
		if not moved.has(v):
			moved[v] = out_verts.size()
			out_verts.append(verts[v])
			out_uvs.append(uvs[v])
		out_index.append(moved[v])
	var arrays := []
	arrays.resize(Mesh.ARRAY_MAX)
	arrays[Mesh.ARRAY_VERTEX] = out_verts
	arrays[Mesh.ARRAY_TEX_UV] = out_uvs
	arrays[Mesh.ARRAY_INDEX] = out_index
	mesh.add_surface_from_arrays(Mesh.PRIMITIVE_TRIANGLES, arrays)


## The triangles of each blade: a blade's front and back are separate strips of triangles a
## few millimeters apart, so strips are found by their shared corners, then paired up.
static func _blades(verts: PackedVector3Array, index: PackedInt32Array) -> Array[PackedInt32Array]:
	var strip_at := {}  # corner -> strip
	var strips: Array[PackedInt32Array] = []
	for t in range(0, index.size(), 3):
		var into := -1
		for k in 3:
			var s: int = strip_at.get(verts[index[t + k]], -1)
			if s < 0 or s == into:
				continue
			if into < 0:
				into = s
			else:  # joins two strips
				strips[into].append_array(strips[s])
				for v in strips[s]:
					strip_at[verts[v]] = into
				strips[s] = PackedInt32Array()
		if into < 0:
			into = strips.size()
			strips.append(PackedInt32Array())
		strips[into].append_array(index.slice(t, t + 3))
		for k in 3:
			strip_at[verts[index[t + k]]] = into
	var middles: Array[Vector3] = []
	strips = strips.filter(func(s: PackedInt32Array) -> bool: return not s.is_empty())
	for s in strips:
		var sum := Vector3.ZERO
		for v in s:
			sum += verts[v]
		middles.append(sum / s.size())
	var blades: Array[PackedInt32Array] = []
	var used := {}
	for a in strips.size():
		if used.has(a):
			continue
		var other := -1
		for b in range(a + 1, strips.size()):
			if not used.has(b) and (other < 0
					or middles[a].distance_squared_to(middles[b]) < middles[a].distance_squared_to(middles[other])):
				other = b
		var blade := strips[a]
		if other >= 0:
			used[other] = true
			blade.append_array(strips[other])
		blades.append(blade)
	return blades


## A shader parameter's value in `material`, or the shader's default.
static func _parameter(material: ShaderMaterial, param: String) -> float:
	var value: Variant = material.get_shader_parameter(param)
	if value == null:
		value = RenderingServer.shader_get_parameter_default(material.shader.get_rid(), param)
	return value if value != null else 0.0  # (headless, there are no shaders to ask)


## Makes a layer sink into the ground between `start` and `end` meters away (its own copies of
## the materials).
static func _set_fade(mesh: Mesh, start: float, end: float) -> void:
	for s in mesh.get_surface_count():
		var material := mesh.surface_get_material(s) as ShaderMaterial
		if material:
			material = material.duplicate()
			material.set_shader_parameter("fade_start", start)
			material.set_shader_parameter("fade_end", end)
			mesh.surface_set_material(s, material)


## The ground taken up by `nodes` (everything drawn in them), as boxes seen from above,
## for build()'s `bare`.
static func bare_under(nodes: Array[Node]) -> Array[Rect2]:
	var bare: Array[Rect2] = []
	for node in nodes:
		for g: GeometryInstance3D in node.find_children("*", "GeometryInstance3D", true, false):
			var box: AABB = g.global_transform * g.get_aabb()
			if box.size.x > 0.2 and box.size.z > 0.2:  # thinner would vanish when shrunk
				bare.append(Rect2(box.position.x, box.position.z, box.size.x, box.size.z).grow(-0.1))
	return bare
