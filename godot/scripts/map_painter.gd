class_name MapPainter
extends RefCounted
## Draws the minimap's base picture: a flat, stylised chart of a level rather than a
## render of it. The ground is painted in plain colors (grass, dirt road, sand, rock,
## water), buildings, walls, bridges and fences appear as their footprints, and trees and
## rocks as small dots, so the places worth finding stand out. It also collects the things
## the minimap draws as icons on top (pickups, portals, campfires, explosives) and names
## the clusters of buildings ("Village", "Graveyard"), which the level scene keeps as
## groups under its root.
##
## How it reads a level: `Terrain` (the main level) is painted from its tile meshes, the
## island from its height field, and a flat field (hub, gallery) is one grass rectangle. The
## level root may define map_rect() to say which area to chart (the hub, island and gallery
## do); a level with a Terrain charts all of it.

## Raster pixels per meter.
const PPM := 2.0
const VOID_COLOR := Color(0.07, 0.09, 0.10)
const GRASS := Color(0.27, 0.40, 0.25)
const DIRT := Color(0.58, 0.47, 0.31)
const SAND := Color(0.74, 0.68, 0.48)
const ROCK := Color(0.40, 0.40, 0.42)
const WATER := Color(0.20, 0.42, 0.64)
const SEA_SHALLOW := Color(0.30, 0.66, 0.70)
const SEA_DEEP := Color(0.11, 0.25, 0.50)
const TREE := Color(0.13, 0.29, 0.17)
const DEAD_TREE := Color(0.36, 0.30, 0.24)
const BOULDER := Color(0.55, 0.55, 0.57)
const OUTLINE := Color(0.07, 0.07, 0.08)
## Footprint colors of the things drawn as shapes, by prefab name (see FOOTPRINTS).
const BUILDING := Color(0.85, 0.66, 0.42)
const STONE := Color(0.72, 0.74, 0.77)
const WOOD := Color(0.60, 0.42, 0.22)
const FENCE := Color(0.50, 0.40, 0.30)
const LOG := Color(0.33, 0.24, 0.16)

## Prefabs (file name without extension) drawn as their footprint, with a color, and
## whether they count as a place worth naming a group for.
const FOOTPRINTS := {
	"cabin": [BUILDING, true], "house_belfry": [BUILDING, true], "tent": [BUILDING, true],
	"conex": [BUILDING, true], "watchtower": [BUILDING, true], "well": [BUILDING, true],
	"fountain_rain": [STONE, true], "crate": [WOOD, false],
	"ruins_arch": [STONE, true], "ruins_gate": [STONE, true], "ruins_pillar": [STONE, true],
	"stone_wall": [STONE, false], "skull_pile": [STONE, false],
	"bridge_wood": [WOOD, true], "bridge_plank": [WOOD, true],
	"fence_wood": [FENCE, false], "barbed_wire": [FENCE, false],
	"tree_fallen": [LOG, false], "log_fallen": [LOG, false],
}
## Prefabs drawn as a dot: radius (m) and color.
const DOTS := {
	"tree_oak": [1.5, TREE], "tree_pine": [1.3, TREE], "tree_pine_tall": [1.3, TREE],
	"tree_dead": [1.2, DEAD_TREE],
	"rock_large": [1.7, BOULDER], "rock_cluster": [1.7, BOULDER], "rock_mossy_pile": [1.5, BOULDER],
}
## Top-level groups of a level that never get a name on the map.
const NOT_PLACES := ["Terrain", "Backdrop", "Nature", "Pickups", "Enemies", "Portals", "Props",
	"Trees", "Mountains", "Surround", "Meadow", "Buzzards", "Walls", "Scenery"]
## Footprints are never thinner than this (m), so fences and walls still show.
const MIN_FOOTPRINT := 1.0

## The chart, PPM pixels per meter, north (-Z) up.
var image: Image
## The area it covers, in world x/z (square).
var rect: Rect2
## Nodes to mark with icons, by kind: pickups, portals and explosives (kept as nodes, since
## they move, respawn and blow up), and campfires as world positions.
var pickups: Array[Pickup] = []
var portals: Array[Portal] = []
var explosives: Array[Node3D] = []
var campfires: Array[Vector3] = []
## Named places: {name: String, at: Vector2 (world x/z)}.
var places: Array[Dictionary] = []

var _level: Node
var _tree: SceneTree


## Charts `level`.
static func paint(level: Node, tree: SceneTree) -> MapPainter:
	var p := MapPainter.new()
	p._level = level
	p._tree = tree
	p._run()
	return p


## Size of the chart in raster pixels.
func pixels() -> int:
	return image.get_width()


## World x/z to raster pixels.
func to_pixel(world: Vector2) -> Vector2:
	return (world - rect.position) * PPM


func _run() -> void:
	var terrain := _tree.get_first_node_in_group("terrain") as Terrain
	if _level.has_method("map_rect"):
		rect = _level.map_rect()
	elif terrain:
		var e := terrain.extent()
		rect = Rect2(-e, -e, e * 2.0, e * 2.0)
	else:
		rect = Rect2(-64.0, -64.0, 128.0, 128.0)
	var side := ceili(maxf(rect.size.x, rect.size.y) * PPM)
	rect.size = Vector2(side, side) / PPM
	image = Image.create(side, side, false, Image.FORMAT_RGBA8)
	image.fill(VOID_COLOR)
	if terrain:
		_paint_terrain(terrain)
	elif _level is IslandScene:
		_paint_island(_level)
	else:
		image.fill_rect(Rect2i(Vector2i.ZERO, Vector2i(side, side)), GRASS)
	_collect(_level)


# --- Ground ---------------------------------------------------------------------------

## Paints the tiles from their models: grass everywhere, then the dirt, sand, rock and
## water faces on top, each filled where it lies. The hills only move the tiles' faces up and
## down, so every kind of tile, each way it is turned, is painted once and stamped wherever
## the layout uses it.
func _paint_terrain(terrain: Terrain) -> void:
	var stamps := {}
	var n := 2 * terrain.half + 1
	var e := terrain.extent()
	for i in terrain.tiles.size():
		var tile := terrain.tiles[i]
		if not stamps.has(tile):
			stamps[tile] = _paint_tile(terrain, tile)
		@warning_ignore("integer_division")
		var at := Vector2(i % n, i / n) * Terrain.TILE - Vector2(e, e)
		var stamp: Image = stamps[tile]
		image.blit_rect(stamp, Rect2i(Vector2i.ZERO, stamp.get_size()), Vector2i(to_pixel(at).round()))


## One tile of the terrain's layout ("name:rotation_degrees") from above.
func _paint_tile(terrain: Terrain, tile: String) -> Image:
	var side := roundi(Terrain.TILE * PPM)
	var stamp := Image.create(side, side, false, image.get_format())
	stamp.fill(GRASS)
	var turn := Basis(Vector3.UP, deg_to_rad(float(tile.get_slice(":", 1))))
	var surfaces := terrain._tile_surfaces(tile.get_slice(":", 0))
	for water_pass in [false, true]:  # water last, over the creek bed
		for surf in surfaces:
			if terrain._is_water(surf[0]) != water_pass:
				continue
			var v: PackedVector3Array = surf[1]
			var uv: PackedVector2Array = surf[3]
			for t in range(0, v.size() - 2, 3):
				var color := WATER
				if not water_pass:
					var u := (uv[t] + uv[t + 1] + uv[t + 2]) / 3.0
					color = _swatch_color(floori(u.x * 8.0), floori(u.y * 4.0))
					if color == GRASS:
						continue
				var tri: Array[Vector2] = []
				for k in 3:
					var w := turn * v[t + k]
					tri.append(Vector2(w.x + Terrain.TILE / 2.0, w.z + Terrain.TILE / 2.0) * PPM)
				_fill_triangle(stamp, tri[0], tri[1], tri[2], color)
	return stamp


## What a palette swatch (column, row) is on the chart.
func _swatch_color(col: int, row: int) -> Color:
	if row != 0:
		return ROCK
	if col >= 6:
		return SAND
	if col >= 4:
		return DIRT
	return GRASS


## Paints the island from its height field: sea over the shelf, sand on the beach, grass
## inland. Sampled every other pixel and filled in blocks, to keep the build quick.
func _paint_island(island: IslandScene) -> void:
	var n := image.get_width()
	for j in range(0, n, 2):
		for i in range(0, n, 2):
			var x := rect.position.x + (i + 1.0) / PPM
			var z := rect.position.y + (j + 1.0) / PPM
			var h := island.height(x, z)
			var color: Color
			if h < 0.0:
				color = SEA_SHALLOW.lerp(SEA_DEEP, smoothstep(-0.6, -5.0, h))
			elif island._is_grass(x, z, h):
				color = GRASS
			else:
				color = SAND
			image.fill_rect(Rect2i(i, j, 2, 2), color)


# --- Things on the ground -------------------------------------------------------------

## Walks the level and paints its scenery, noting the icons and named places. Instanced
## prefabs are classified by file name and not entered.
func _collect(level: Node) -> void:
	for group in level.get_children():
		var found: Array[Vector2] = []
		_walk(group, found)
		if group is Node3D and group.scene_file_path == "" and not found.is_empty() \
				and not group.name in NOT_PLACES:
			var mean := Vector2.ZERO
			for f in found:
				mean += f
			places.append({"name": _humanize(group.name), "at": mean / found.size()})


func _walk(node: Node, found: Array[Vector2]) -> void:
	if node is Pickup:
		pickups.append(node)
		return
	if node is Portal:
		portals.append(node)
		return
	var n3 := node as Node3D
	if n3 and n3.scene_file_path != "":
		_classify(n3, n3.scene_file_path.get_file().get_basename(), found)
		return
	for c in node.get_children():
		_walk(c, found)


func _classify(node: Node3D, prefab: String, found: Array[Vector2]) -> void:
	var at := Vector2(node.global_position.x, node.global_position.z)
	if DOTS.has(prefab):
		_fill_circle(to_pixel(at), DOTS[prefab][0] * PPM, DOTS[prefab][1])
	elif FOOTPRINTS.has(prefab):
		var info: Array = FOOTPRINTS[prefab]
		_footprint(node, info[0])
		if info[1]:
			found.append(at)
	elif prefab == "campfire":
		campfires.append(node.global_position)
		found.append(at)
	elif prefab == "gas_can" or prefab == "barrel_explosive":
		explosives.append(node)


## Fills the footprint of a node's meshes (their box in the node's own frame, turned and
## scaled as the node is) in `color`, edged in dark.
func _footprint(node: Node3D, color: Color) -> void:
	var inv := node.global_transform.affine_inverse()
	var lo := Vector2(INF, INF)
	var hi := Vector2(-INF, -INF)
	for mi: MeshInstance3D in node.find_children("*", "MeshInstance3D", true, false):
		var box := mi.get_aabb()
		var to_local := inv * mi.global_transform
		for k in 8:
			var corner: Vector3 = to_local * box.get_endpoint(k)
			lo = lo.min(Vector2(corner.x, corner.z))
			hi = hi.max(Vector2(corner.x, corner.z))
	if lo.x == INF:
		lo = Vector2(-1.0, -1.0)
		hi = Vector2(1.0, 1.0)
	# Never thinner than MIN_FOOTPRINT in the world.
	var s := Vector2(node.global_basis.x.length(), node.global_basis.z.length())
	for axis in 2:
		var need := MIN_FOOTPRINT / maxf(s[axis], 0.001)
		if hi[axis] - lo[axis] < need:
			var mid := (hi[axis] + lo[axis]) / 2.0
			lo[axis] = mid - need / 2.0
			hi[axis] = mid + need / 2.0
	var edge := 0.5 / PPM * 2.0
	for pass_color in [OUTLINE, color]:
		var grow := edge / maxf(s.x, s.y) if pass_color == OUTLINE else 0.0
		var corners: Array[Vector2] = []
		for c in [Vector2(lo.x - grow, lo.y - grow), Vector2(hi.x + grow, lo.y - grow),
				Vector2(hi.x + grow, hi.y + grow), Vector2(lo.x - grow, hi.y + grow)]:
			var w := node.global_transform * Vector3(c.x, 0.0, c.y)
			corners.append(to_pixel(Vector2(w.x, w.z)))
		_fill_triangle(image, corners[0], corners[1], corners[2], pass_color)
		_fill_triangle(image, corners[0], corners[2], corners[3], pass_color)


## "NorthPond" -> "North Pond".
func _humanize(s: String) -> String:
	var out := ""
	for i in s.length():
		var ch := s[i]
		if i > 0 and ch != ch.to_lower() and s[i - 1] == s[i - 1].to_lower() and s[i - 1] != "_":
			out += " "
		out += ch
	return out.replace("_", " ")


# --- Pixel filling --------------------------------------------------------------------

func _fill_circle(c: Vector2, r: float, color: Color) -> void:
	var n := image.get_width()
	for y in range(maxi(floori(c.y - r), 0), mini(ceili(c.y + r) + 1, n)):
		for x in range(maxi(floori(c.x - r), 0), mini(ceili(c.x + r) + 1, n)):
			if Vector2(x + 0.5, y + 0.5).distance_squared_to(c) <= r * r:
				image.set_pixel(x, y, color)


## Fills the pixels of `on` whose centers lie in the triangle (corners in raster pixels).
func _fill_triangle(on: Image, a: Vector2, b: Vector2, c: Vector2, color: Color) -> void:
	var n := on.get_width()
	var d := (b.y - c.y) * (a.x - c.x) + (c.x - b.x) * (a.y - c.y)
	if absf(d) < 0.00001:
		return
	var x0 := maxi(floori(minf(a.x, minf(b.x, c.x))), 0)
	var x1 := mini(ceili(maxf(a.x, maxf(b.x, c.x))), n - 1)
	var y0 := maxi(floori(minf(a.y, minf(b.y, c.y))), 0)
	var y1 := mini(ceili(maxf(a.y, maxf(b.y, c.y))), n - 1)
	for y in range(y0, y1 + 1):
		for x in range(x0, x1 + 1):
			var px := x + 0.5
			var py := y + 0.5
			var l1 := ((b.y - c.y) * (px - c.x) + (c.x - b.x) * (py - c.y)) / d
			var l2 := ((c.y - a.y) * (px - c.x) + (a.x - c.x) * (py - c.y)) / d
			if l1 >= 0.0 and l2 >= 0.0 and l1 + l2 <= 1.0:
				on.set_pixel(x, y, color)
