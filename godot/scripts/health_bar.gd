class_name HealthBar
extends Control
## Health readout in a Faceted Glass panel (see FacetStyle): a HEALTH label, the number,
## and a slanted bar that fades from green through yellow to red as health runs out.
## The fill eases to its new value, and damage leaves a pale chunk behind that drains
## away a moment later so the size of each hit is easy to read. Below a quarter of
## health the panel's rim pulses red.

const FULL_COLOR := Color(0.44, 0.72, 0.23)
const HALF_COLOR := Color(0.95, 0.78, 0.22)
const EMPTY_COLOR := Color(0.88, 0.2, 0.14)
const TRAIL_COLOR := Color(1.0, 0.95, 0.85, 0.75)
const TRACK_COLOR := Color(0.02, 0.03, 0.05, 0.9)
const CRITICAL := 0.25

## Seconds the fill takes to reach a new value, and the damage chunk's wait before draining.
const FILL_TIME := 0.15
const TRAIL_DELAY := 0.35
const TRAIL_TIME := 0.4

const PAD := 20.0
const BAR_TOP := 38.0
const BAR_HEIGHT := 14.0
const SLANT := 10.0

## Displayed fractions (0..1) of the fill and of the damage trail behind it.
var _fill := 1.0
var _trail := 1.0
var _health := 100.0
var _tween: Tween


func _ready() -> void:
	mouse_filter = Control.MOUSE_FILTER_IGNORE


func _process(_delta: float) -> void:
	if _fill <= CRITICAL:
		queue_redraw()


func set_health(health: float, max_health: float) -> void:
	_health = health
	var target := clampf(health / maxf(max_health, 1.0), 0.0, 1.0)
	if _tween:
		_tween.kill()
	_tween = create_tween().set_parallel()
	_tween.tween_method(_set_fill, _fill, target, FILL_TIME)
	if target < _trail:
		_tween.tween_method(_set_trail, _trail, target, TRAIL_TIME).set_delay(TRAIL_DELAY)
	else:
		_trail = target  # healing: no trail, the fill grows into place
	queue_redraw()


func _set_fill(v: float) -> void:
	_fill = v
	queue_redraw()


func _set_trail(v: float) -> void:
	_trail = v
	queue_redraw()


## Green at full health, yellow at half, red when empty.
static func color_for(fraction: float) -> Color:
	if fraction >= 0.5:
		return HALF_COLOR.lerp(FULL_COLOR, (fraction - 0.5) * 2.0)
	return EMPTY_COLOR.lerp(HALF_COLOR, fraction * 2.0)


func _draw() -> void:
	var rim := FacetStyle.RIM
	if _fill <= CRITICAL:
		rim = FacetStyle.RIM.lerp(FacetStyle.RIM_DANGER, 0.55 + 0.45 * sin(Time.get_ticks_msec() * 0.012))
	FacetStyle.draw_panel(self, Rect2(Vector2.ZERO, size), Vector4(0.0, 18.0, 0.0, 18.0), rim)

	FacetStyle.text(self, Vector2(PAD, 28.0), "HEALTH", 13, FacetStyle.TEXT_DIM)
	var number_width := 80.0
	FacetStyle.text(self, Vector2(size.x - PAD - SLANT - number_width, 30.0), str(ceili(_health)), 26,
			FacetStyle.TEXT, HORIZONTAL_ALIGNMENT_RIGHT, number_width)

	var x0 := PAD
	var x1 := size.x - PAD - SLANT
	var w := x1 - x0
	var y0 := BAR_TOP
	var y1 := BAR_TOP + BAR_HEIGHT
	draw_colored_polygon(FacetStyle.slanted(x0, x1, y0, y1, SLANT), TRACK_COLOR)
	if _trail > _fill:
		draw_colored_polygon(FacetStyle.slanted(x0 + w * _fill, x0 + w * _trail, y0, y1, SLANT), TRAIL_COLOR)
	if _fill > 0.0:
		var c := color_for(_fill)
		draw_colored_polygon(FacetStyle.slanted(x0, x0 + w * _fill, y0, y1, SLANT), c)
		# A lighter band along the top gives the fill a cut-glass edge.
		var xe := x0 + w * _fill
		var band := BAR_HEIGHT * 0.35
		var inset := SLANT * (1.0 - 0.35)
		draw_colored_polygon(PackedVector2Array([
			Vector2(x0 + SLANT, y0), Vector2(xe + SLANT, y0),
			Vector2(xe + inset, y0 + band), Vector2(x0 + inset, y0 + band)]), c.lightened(0.3))
