@tool
class_name Hub
extends Node3D
## The hub: the level the game starts in (scenes/hub.tscn), played with the dev console's
## `scene hub`. A wide, dead flat field of grass, painted like the other levels' grassy
## ground (FlatGround), with invisible walls round its edge so you can't walk off it. In
## it stand portals (scripts/portal.gd), each with the name of a level above it; walking
## through one takes you there. The field is carpeted with grass like the island's
## (GrassField), kept off the portals, and ringed by distant mountains like the main
## level's backdrop, with groves of trees scattered round the edges of the field (the
## middle is left clear for the portals). The ground, grass, trees, mountains and walls are
## built here when the node enters the tree (also in the editor); the portals and PlayerStart (where the
## player starts, facing the way it faces) are ordinary nodes in the scene, to move or
## add to in the editor.

## Half the width of the square field (m).
const HALF_SIZE := 80.0
## Height of the invisible walls round it.
const WALL_HEIGHT := 8.0
## Seeds the grass's scatter, so it's the same every time.
const GRASS_SEED := 31
## Half the width of the square of plain ground out beyond the field, under the mountains'
## feet (m), and the size of its faces.
const SURROUND_HALF := 420.0
const SURROUND_STEP := 10.0
## Half the width of the square covered by the distant meadow (m): to the far mountains' feet.
const MEADOW_HALF := 260.0
## Seeds the mountains' placement.
const MOUNTAIN_SEED := 7
const MOUNTAIN := preload("res://prefabs/terrain/terrain_mountain.tscn")
## Seeds the trees' placement.
const TREE_SEED := 19
## The trees (prefab, weight) a grove is made of, and the rarer scenery sprinkled among them.
const TREES := [
	[preload("res://prefabs/scenery/tree_oak.tscn"), 5],
	[preload("res://prefabs/scenery/tree_pine.tscn"), 4],
	[preload("res://prefabs/scenery/tree_pine_tall.tscn"), 2],
	[preload("res://prefabs/scenery/tree_dead.tscn"), 1],
]
const UNDERGROWTH := [
	preload("res://prefabs/scenery/tree_stump.tscn"),
	preload("res://prefabs/scenery/bush.tscn"),
	preload("res://prefabs/scenery/bush_tall.tscn"),
]
## The fallen trees: the big one with its broken snag and the plain log, how many to lay
## (some just outside the clearing where they're seen from the start, some in the groves),
## and how near another tree they may lie (m).
const FALLEN := [
	[preload("res://prefabs/scenery/tree_fallen.tscn"), 3],
	[preload("res://prefabs/scenery/log_fallen.tscn"), 2],
]
const FALLEN_NEAR_CLEARING := 5
const FALLEN_IN_GROVES := 5
const FALLEN_SPACING := 7.0
## Groves: (x, z) of the middle and the radius (m). Together with a few loose trees.
const GROVES := [
	[Vector3(-48.0, 0.0, -42.0, ), 12.0], [Vector3(-60.0, 0.0, 8.0), 10.0], [Vector3(-38.0, 0.0, 46.0), 11.0],
	[Vector3(44.0, 0.0, -50.0), 12.0], [Vector3(58.0, 0.0, -2.0), 9.0], [Vector3(40.0, 0.0, 52.0), 11.0],
	[Vector3(0.0, 0.0, -66.0), 10.0], [Vector3(2.0, 0.0, 66.0), 8.0],
]
## Nothing is planted in this box round the portals and where the player starts (x and z, m),
## and trees keep this far apart (m).
const CLEARING := Rect2(-24.0, -24.0, 48.0, 56.0)
const TREE_SPACING := 4.5
## The two rings of mountains: how many, the distance range from the center (m) and the
## scale range. The far ring is tall and hazy; the near one fills the gaps below it.
const MOUNTAIN_RINGS := [
	{"count": 18, "radius": Vector2(185.0, 220.0), "scale": Vector2(5.2, 6.8)},
	{"count": 14, "radius": Vector2(125.0, 150.0), "scale": Vector2(2.6, 3.6)},
]


func _ready() -> void:
	build()
	if not Engine.is_editor_hint():
		_place_player.call_deferred()  # once the world around it is ready


## The area the minimap charts: the field.
func map_rect() -> Rect2:
	return Rect2(-HALF_SIZE, -HALF_SIZE, HALF_SIZE * 2.0, HALF_SIZE * 2.0)


## Builds the ground, grass and walls (freeing any built before; the saved nodes stay).
func build() -> void:
	for c in get_children():
		if c.owner == null:  # built here, not saved in the scene
			c.free()
	var field := Rect2(-HALF_SIZE, -HALF_SIZE, HALF_SIZE * 2.0, HALF_SIZE * 2.0)
	add_child(FlatGround.build(field))
	add_child(_surround(field))
	var keep_off: Array[Node] = []
	var portals := get_node_or_null("Portals")
	if portals:
		keep_off.append(portals)
	# Normal grass goes on past the field's edge as far as it's drawn from the player (who
	# can't go beyond the walls), so the field's grass runs on over the plain ground.
	var reach := field.grow(GrassField.RANGE)
	var grass := GrassField.build(reach, GRASS_SEED, func(_x: float, _z: float) -> float: return 0.0,
		GrassField.bare_under(keep_off))
	if grass:
		add_child(grass)
	# Beyond that, grass all the way to the mountains: big tufts, drawn from far off.
	var outer := Rect2(-MEADOW_HALF, -MEADOW_HALF, MEADOW_HALF * 2.0, MEADOW_HALF * 2.0)
	var meadow := GrassField.build(outer, GRASS_SEED + 1, func(_x: float, _z: float) -> float: return 0.0,
		[reach.grow(-4.0)] as Array[Rect2], GrassField.FAR_MEADOW)
	if meadow:
		meadow.name = "Meadow"
		add_child(meadow)
	add_child(_trees())
	add_child(_mountains())
	var walls := StaticBody3D.new()
	walls.name = "Walls"
	for side in 4:
		var shape := CollisionShape3D.new()
		var box := BoxShape3D.new()
		box.size = Vector3(HALF_SIZE * 2.0 + 2.0, WALL_HEIGHT, 1.0)
		shape.shape = box
		shape.rotation.y = side * PI * 0.5
		shape.position = Basis(Vector3.UP, side * PI * 0.5) * Vector3(0.0, WALL_HEIGHT * 0.5, HALF_SIZE + 0.5)
		walls.add_child(shape)
	add_child(walls)


## Plain ground all the way out past the mountains, in four strips round the field, so the
## mountains stand on grass with no gap between them and the field. (Coarse faces: nobody
## goes near it.)
func _surround(field: Rect2) -> Node3D:
	var root := Node3D.new()
	root.name = "Surround"
	var far := SURROUND_HALF
	var near := HALF_SIZE
	for strip in [
		Rect2(-far, -far, far - near, far * 2.0),  # left
		Rect2(near, -far, far - near, far * 2.0),  # right
		Rect2(-near, -far, near * 2.0, far - near),  # back
		Rect2(-near, near, near * 2.0, far - near),  # front
	]:
		root.add_child(FlatGround.build(strip, SURROUND_STEP))
	return root


## Groves of trees round the field, each a loose cluster of oaks and pines with the odd dead
## tree, stump, fallen trunk and bush among them, a few loose trees between the groves, all
## turned and sized a little differently. None stand in the clearing round the portals or
## too close to each other.
func _trees() -> Node3D:
	var root := Node3D.new()
	root.name = "Trees"
	var rng := RandomNumberGenerator.new()
	rng.seed = TREE_SEED
	var spots: Array[Vector2] = []
	var total := 0.0
	for t in TREES:
		total += t[1]
	var limit := HALF_SIZE - 4.0
	# Fallen trees first, so they get their room: a ring just outside the clearing, then
	# among the groves.
	for k in FALLEN_NEAR_CLEARING:
		var angle := TAU * (k + rng.randf_range(0.1, 0.9)) / FALLEN_NEAR_CLEARING
		_lay(root, spots, Vector2.from_angle(angle) * rng.randf_range(34.0, 44.0), rng, limit)
	for k in FALLEN_IN_GROVES:
		var grove: Array = GROVES[rng.randi() % GROVES.size()]
		var center: Vector3 = grove[0]
		_lay(root, spots, Vector2(center.x, center.z) + Vector2.from_angle(rng.randf() * TAU) * grove[1] * rng.randf(),
			rng, limit)
	for grove in GROVES:
		var center: Vector3 = grove[0]
		var radius: float = grove[1]
		for k in int(radius * 0.9):
			var at := Vector2(center.x, center.z) + Vector2.from_angle(rng.randf() * TAU) * radius * sqrt(rng.randf())
			_plant(root, spots, at, rng, total, limit)
	for k in 24:  # loose trees between the groves
		var at := Vector2(rng.randf_range(-limit, limit), rng.randf_range(-limit, limit))
		_plant(root, spots, at, rng, total, limit)
	return root


## Lays a fallen tree at `at` (turned any way) unless it's in the clearing, off the field
## or too near another; it takes a few tries nearby to find room.
func _lay(root: Node3D, spots: Array[Vector2], at: Vector2, rng: RandomNumberGenerator, limit: float) -> void:
	for attempt in 12:
		var spot := at + Vector2.from_angle(rng.randf() * TAU) * rng.randf() * 6.0 * attempt / 12.0
		if absf(spot.x) > limit or absf(spot.y) > limit or CLEARING.has_point(spot):
			continue
		var clear := true
		for other in spots:
			if other.distance_to(spot) < FALLEN_SPACING:
				clear = false
				break
		if not clear:
			continue
		spots.append(spot)
		var prefab: PackedScene = FALLEN[0][0] if rng.randf() < 0.6 else FALLEN[1][0]
		var node: Node3D = prefab.instantiate()
		node.scale *= rng.randf_range(0.9, 1.25)
		node.rotation.y = rng.randf() * TAU
		node.position = Vector3(spot.x, 0.0, spot.y)
		root.add_child(node)
		return


## Plants one tree (or the odd bit of undergrowth) at `at`, unless it's in the clearing, off
## the field or too near one already.
func _plant(root: Node3D, spots: Array[Vector2], at: Vector2, rng: RandomNumberGenerator,
		total: float, limit: float) -> void:
	if absf(at.x) > limit or absf(at.y) > limit or CLEARING.has_point(at):
		return
	for other in spots:
		if other.distance_to(at) < TREE_SPACING:
			return
	spots.append(at)
	var prefab: PackedScene
	if rng.randf() < 0.18:
		prefab = UNDERGROWTH[rng.randi() % UNDERGROWTH.size()]
	else:
		var pick := rng.randf() * total
		for t in TREES:
			pick -= t[1]
			if pick <= 0.0:
				prefab = t[0]
				break
	var node: Node3D = prefab.instantiate()
	node.scale *= rng.randf_range(0.8, 1.3)
	node.rotation.y = rng.randf() * TAU
	node.position = Vector3(at.x, 0.0, at.y)
	root.add_child(node)


## The rings of mountains round the field, half a step round from each other so they
## don't line up, each turned a random way.
func _mountains() -> Node3D:
	var root := Node3D.new()
	root.name = "Mountains"
	var rng := RandomNumberGenerator.new()
	rng.seed = MOUNTAIN_SEED
	for ring in MOUNTAIN_RINGS.size():
		var info: Dictionary = MOUNTAIN_RINGS[ring]
		var count: int = info.count
		for k in count:
			var angle := TAU * (k + 0.5 * ring) / count + rng.randf_range(-0.1, 0.1)
			var radius := rng.randf_range(info.radius.x, info.radius.y)
			var mountain: Node3D = MOUNTAIN.instantiate()
			var size := rng.randf_range(info.scale.x, info.scale.y)
			mountain.scale = Vector3(size, size * rng.randf_range(1.0, 1.15), size)
			mountain.rotation.y = rng.randf_range(0.0, TAU)
			mountain.position = Vector3(cos(angle) * radius, -4.0, sin(angle) * radius)
			root.add_child(mountain)
	return root


## Puts the player at PlayerStart, facing the way it faces, and makes that where they
## come back after dying.
func _place_player() -> void:
	var player := get_tree().get_first_node_in_group("player") as Node3D
	var start := get_node_or_null("PlayerStart") as Node3D
	if player == null or start == null:
		return
	var at := start.global_position
	at.y = 0.1
	player.set_spawn(Transform3D(Basis(Vector3.UP, start.global_rotation.y), at))
