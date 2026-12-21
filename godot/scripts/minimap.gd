extends Control
## North-up chart of the level with an arrow for the player's position and facing.
## It isn't a picture of the level but a stylised map of it (see MapPainter): flat ground
## colors, building footprints and dots for trees, with the places worth finding marked by
## icons (weapons, ammo, health, gems, powerups, portals, campfires, explosives) and named
## ("Village", "Graveyard"). Living enemies show as red diamonds. The chart is painted once
## at startup (call refresh() to repaint it); the icons follow their pickups and enemies as
## they move. The corner minimap shows a window around the player that scrolls as they move;
## the "toggle_map" action shows the whole map, with a key to the icons.

@export var player_path: NodePath
## Meters across the corner minimap's window.
@export var window_meters := 64.0
## Screen pixels across the corner minimap.
@export var small_side := 256.0
## Most screen pixels per map pixel on the large map (it otherwise fills the screen's height).
@export var large_scale := 3.0
@export var margin := 12.0

const FRAME_COLOR := FacetStyle.RIM
const ARROW_COLOR := Color(0.92, 0.97, 1.0)
const ENEMY_COLOR := Color(0.95, 0.15, 0.1)
const ICON_OUTLINE := Color(0.03, 0.04, 0.06, 0.95)
const WEAPON_COLOR := Color(1.0, 0.72, 0.15)
const AMMO_COLOR := Color(0.75, 0.82, 0.95)
const HEALTH_COLOR := Color(0.35, 0.95, 0.4)
const GEM_COLOR := Color(0.55, 1.0, 0.3)
const POWERUP_COLOR := Color(0.35, 0.95, 1.0)
const PORTAL_COLOR := Color(0.85, 0.5, 1.0)
const CAMP_COLOR := Color(1.0, 0.5, 0.15)
const EXPLOSIVE_COLOR := Color(0.9, 0.25, 0.2)
const PLACE_COLOR := Color(1.0, 0.95, 0.8)
## Size of the cut corners (top-left and bottom-right) of the faceted frame.
const CHAMFER := 14.0
## What the large map's key shows: icon kind and name.
const KEY := [["weapon", "Weapon"], ["ammo", "Ammo"], ["health", "Health"], ["gem", "Gem"],
	["powerup", "Powerup"], ["portal", "Portal"], ["camp", "Campfire"], ["explosive", "Explosive"],
	["enemy", "Enemy"]]

var _player: Node3D
var _map: MapPainter
var _texture: ImageTexture
var _large := false


func _ready() -> void:
	_player = get_node(player_path)
	texture_filter = CanvasItem.TEXTURE_FILTER_LINEAR
	mouse_filter = Control.MOUSE_FILTER_IGNORE
	get_viewport().size_changed.connect(_layout)
	_layout()
	refresh.call_deferred()  # once the level around the player is ready


## Repaints the chart from the level as it is now.
func refresh() -> void:
	var level := _player.get_parent().get_node_or_null("Level")
	if level == null:
		return
	_map = MapPainter.paint(level, get_tree())
	_texture = ImageTexture.create_from_image(_map.image)
	_layout()


func _unhandled_input(event: InputEvent) -> void:
	if event.is_action_pressed("toggle_map"):
		_large = not _large
		_layout()


func _layout() -> void:
	var screen := get_viewport_rect().size
	var side := small_side
	if _large:
		var fit := minf(screen.x, screen.y) - margin * 6.0
		side = float(_map.pixels()) * large_scale if _map else fit
		side = minf(side, fit)
	size = Vector2(side, side)
	position = (screen - size) / 2.0 if _large else Vector2(screen.x - side - margin, margin)
	queue_redraw()


func _process(_delta: float) -> void:
	queue_redraw()


func _draw() -> void:
	var rect := Rect2(Vector2.ZERO, size)
	var cut := CHAMFER * (1.5 if _large else 1.0)
	var cuts := Vector4(cut, 0.0, cut, 0.0)
	# Faceted frame; the map itself is clipped to the same cut-corner shape.
	draw_colored_polygon(FacetStyle.chamfer(rect.grow(7.0), cuts + Vector4(7, 0, 7, 0)), Color(FRAME_COLOR, 0.14))
	draw_colored_polygon(FacetStyle.chamfer(rect.grow(4.0), cuts + Vector4(4, 0, 4, 0)), FRAME_COLOR)
	draw_colored_polygon(FacetStyle.chamfer(rect.grow(2.0), cuts + Vector4(2, 0, 2, 0)), Color(0.03, 0.05, 0.08))
	if _map == null:
		return

	# World XZ -> chart pixels (north-up: +X right, +Z down).
	var map_px := float(_map.pixels())
	var p := _player.global_position
	var player_px := _map.to_pixel(Vector2(p.x, p.z))
	var region := Rect2(Vector2.ZERO, Vector2(map_px, map_px))
	if not _large:
		# Window centered on the player, held inside the chart at its edges.
		var w := minf(window_meters * MapPainter.PPM, map_px)
		var origin := (player_px - Vector2(w, w) / 2.0).clamp(Vector2.ZERO, Vector2(map_px - w, map_px - w))
		region = Rect2(origin, Vector2(w, w))
	var shape := FacetStyle.chamfer(rect, cuts)
	var uvs := PackedVector2Array()
	for v in shape:
		uvs.append((region.position + v / size * region.size) / map_px)
	draw_colored_polygon(shape, Color.WHITE, uvs, _texture)

	# A gold diamond marks north on the top edge.
	var n_at := Vector2(size.x / 2.0, -2.0)
	var nr := 11.0 if _large else 9.0
	draw_colored_polygon(FacetStyle.diamond(n_at, nr), FacetStyle.RIM_GOLD)
	var fs := 14 if _large else 11
	draw_string(FacetStyle.font(), n_at + Vector2(-fs * 0.32, fs * 0.36), "N", HORIZONTAL_ALIGNMENT_LEFT, -1, fs, Color(0.04, 0.06, 0.09))

	var k := size / region.size
	var r := 4.5 if _large else 4.0
	var inside := rect.grow(-r)
	var screen_at := func(world: Vector3) -> Vector2:
		return (_map.to_pixel(Vector2(world.x, world.z)) - region.position) * k

	for pos in _map.campfires:
		var at: Vector2 = screen_at.call(pos)
		if inside.has_point(at):
			_icon("camp", at, r)
	for e in _map.explosives:
		if is_instance_valid(e):
			var at: Vector2 = screen_at.call(e.global_position)
			if inside.has_point(at):
				_icon("explosive", at, r * 0.6)
	for pk in _map.pickups:
		if not is_instance_valid(pk) or not pk.get("_available"):
			continue
		var at: Vector2 = screen_at.call(pk.global_position)
		if inside.has_point(at):
			_icon(_pickup_kind(pk), at, r * (0.6 if pk.kind == Pickup.Kind.GEM else 1.0))
	for pt in _map.portals:
		if not is_instance_valid(pt):
			continue
		var at: Vector2 = screen_at.call(pt.global_position)
		if inside.has_point(at):
			_icon("portal", at, r * 1.3)
			if pt.title != "":
				_label(at + Vector2(0.0, r * 1.3 + 9.0), pt.title, PORTAL_COLOR.lerp(Color.WHITE, 0.4), inside)
	for e in get_tree().get_nodes_in_group("enemies"):
		if e.dead:
			continue
		var at: Vector2 = screen_at.call(e.global_position)
		if inside.has_point(at):
			_icon("enemy", at, r * 0.8)

	# Names over the icons, so they stay readable.
	for place in _map.places:
		var at: Vector2 = (_map.to_pixel(place.at) - region.position) * k
		_label(at, place.name, PLACE_COLOR, inside)

	var center := ((player_px - region.position) * k).clamp(Vector2.ZERO, size)
	var yaw := _player.global_rotation.y
	var fwd := Vector2(-sin(yaw), -cos(yaw))
	var side := Vector2(-fwd.y, fwd.x)
	var pr := r * 1.4
	var arrow := PackedVector2Array([
		center + fwd * pr * 1.6,
		center - fwd * pr + side * pr,
		center - fwd * pr * 0.4,
		center - fwd * pr - side * pr,
	])
	draw_colored_polygon(arrow, ARROW_COLOR)
	arrow.append(arrow[0])
	draw_polyline(arrow, Color(0.02, 0.04, 0.07), 1.5)

	if _large:
		_draw_key(rect)


func _pickup_kind(pk: Pickup) -> String:
	match pk.kind:
		Pickup.Kind.WEAPON:
			return "weapon"
		Pickup.Kind.AMMO:
			return "ammo"
		Pickup.Kind.HEALTH:
			return "health"
		Pickup.Kind.GEM:
			return "gem"
	return "powerup"


## Centered text, kept inside `bounds`.
func _label(at: Vector2, text: String, color: Color, bounds: Rect2) -> void:
	var fs := 13 if _large else 10
	var w := FacetStyle.font().get_string_size(text, HORIZONTAL_ALIGNMENT_LEFT, -1, fs).x
	var pos := Vector2(clampf(at.x - w / 2.0, bounds.position.x, bounds.end.x - w), at.y)
	if not bounds.has_point(Vector2(at.x, at.y)):
		return
	FacetStyle.text(self, pos, text, fs, color)


## The icons' key along the bottom of the large map.
func _draw_key(rect: Rect2) -> void:
	var fs := 11
	var font := FacetStyle.font()
	var gap := 12.0
	var total := 0.0
	for item in KEY:
		total += 12.0 + font.get_string_size(item[1], HORIZONTAL_ALIGNMENT_LEFT, -1, fs).x + gap
	total -= gap
	var strip := Rect2(rect.end.x - total - 38.0, rect.end.y - 34.0, total + 28.0, 24.0)  # right, clear of the health panel
	draw_colored_polygon(FacetStyle.chamfer(strip, Vector4(0, 8, 0, 8)), Color(0.02, 0.04, 0.07, 0.82))
	var x := strip.position.x + 14.0
	for item in KEY:
		_icon(item[0], Vector2(x, strip.get_center().y), 4.5)
		FacetStyle.text(self, Vector2(x + 10.0, strip.get_center().y + 4.5), item[1], fs, FacetStyle.TEXT)
		x += 12.0 + font.get_string_size(item[1], HORIZONTAL_ALIGNMENT_LEFT, -1, fs).x + gap


## One map icon of `r` pixels, drawn over a dark edge so it reads on any ground.
func _icon(kind: String, at: Vector2, r: float) -> void:
	match kind:
		"weapon":
			_shape(FacetStyle.diamond(at, r * 1.3), at, WEAPON_COLOR)
		"ammo":
			_shape(_square(at, r * 0.6), at, AMMO_COLOR)
		"health":
			var t := r * 0.35
			_shape(PackedVector2Array([
				at + Vector2(-t, -r), at + Vector2(t, -r), at + Vector2(t, -t), at + Vector2(r, -t),
				at + Vector2(r, t), at + Vector2(t, t), at + Vector2(t, r), at + Vector2(-t, r),
				at + Vector2(-t, t), at + Vector2(-r, t), at + Vector2(-r, -t), at + Vector2(-t, -t)]),
				at, HEALTH_COLOR)
		"gem":
			_shape(FacetStyle.diamond(at, r), at, GEM_COLOR)
		"powerup":
			var pts := PackedVector2Array()
			for i in 8:
				var a := i * PI / 4.0
				pts.append(at + Vector2(sin(a), -cos(a)) * (r * 1.5 if i % 2 == 0 else r * 0.6))
			_shape(pts, at, POWERUP_COLOR)
		"portal":
			draw_arc(at, r, 0.0, TAU, 20, ICON_OUTLINE, 5.0)
			draw_arc(at, r, 0.0, TAU, 20, PORTAL_COLOR, 2.5)
			draw_circle(at, r * 0.35, PORTAL_COLOR)
		"camp":
			_shape(PackedVector2Array([at + Vector2(0, -r * 1.2), at + Vector2(r, r * 0.8), at + Vector2(-r, r * 0.8)]),
				at, CAMP_COLOR)
		"explosive":
			_shape(_square(at, r), at, EXPLOSIVE_COLOR)
		"enemy":
			_shape(FacetStyle.diamond(at, r), at, ENEMY_COLOR)


func _square(at: Vector2, r: float) -> PackedVector2Array:
	return PackedVector2Array([at + Vector2(-r, -r), at + Vector2(r, -r), at + Vector2(r, r), at + Vector2(-r, r)])


## `pts` filled in `color` over a larger dark copy of itself.
func _shape(pts: PackedVector2Array, at: Vector2, color: Color) -> void:
	var outline := PackedVector2Array()
	for v in pts:
		outline.append(at + (v - at) * 1.4 + (v - at).normalized() * 0.8)
	draw_colored_polygon(outline, ICON_OUTLINE)
	draw_colored_polygon(pts, color)
