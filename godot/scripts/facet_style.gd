class_name FacetStyle
extends RefCounted
## Shared look of the "Faceted Glass" HUD: dark glass panels with chamfered corners, a
## thin glowing rim, and angular type. Every HUD piece draws its frame through here so
## they all match. Colors come from the game's accent palette.

const RIM := Color("3FB6C4")
const RIM_GOLD := Color("D6A83A")
const RIM_DANGER := Color("E0452C")
const GLASS_TOP := Color(0.07, 0.11, 0.16, 0.86)
const GLASS_BOTTOM := Color(0.03, 0.05, 0.08, 0.9)
const TEXT := Color(0.92, 0.97, 1.0)
const TEXT_DIM := Color(0.62, 0.83, 0.86)
const TEXT_GREEN := Color("C9F0A0")
const SHADOW := Color(0, 0, 0, 0.85)

static var _font: Font


## Angular HUD type. Uses Chakra Petch (or a similar squared face) when it is installed
## and falls back to Godot's default font otherwise.
static func font() -> Font:
	if _font == null:
		var f := SystemFont.new()
		f.font_names = PackedStringArray(["Chakra Petch", "Rajdhani", "Oxanium", "DIN Condensed", "Bahnschrift", "Avenir Next Condensed"])
		f.font_weight = 700
		f.fallbacks = [ThemeDB.fallback_font]
		_font = f
	return _font


## A rectangle with its corners cut off at 45 degrees. `cuts` holds the cut size of the
## top-left, top-right, bottom-right and bottom-left corners (0 keeps a corner square).
static func chamfer(rect: Rect2, cuts: Vector4) -> PackedVector2Array:
	var p := rect.position
	var e := rect.end
	var pts := PackedVector2Array()
	for pair in [
		[Vector2(p.x, p.y + cuts.x), Vector2(p.x + cuts.x, p.y)],
		[Vector2(e.x - cuts.y, p.y), Vector2(e.x, p.y + cuts.y)],
		[Vector2(e.x, e.y - cuts.z), Vector2(e.x - cuts.z, e.y)],
		[Vector2(p.x + cuts.w, e.y), Vector2(p.x, e.y - cuts.w)],
	]:
		if pair[0].is_equal_approx(pair[1]):
			pts.append(pair[0])
		else:
			pts.append(pair[0])
			pts.append(pair[1])
	return pts


## Draws a glass panel: a glowing rim, a dark gradient pane inside it and a faint
## highlight facet across the top-left, like a cut stone catching the light.
static func draw_panel(ci: CanvasItem, rect: Rect2, cuts: Vector4, rim: Color = RIM) -> void:
	ci.draw_colored_polygon(chamfer(rect.grow(3.0), cuts + Vector4.ONE * 3.0), Color(rim, 0.16))
	ci.draw_colored_polygon(chamfer(rect, cuts), rim)
	var inner := rect.grow(-2.0)
	var inner_cuts := (cuts - Vector4.ONE * 1.7).max(Vector4.ZERO) * Vector4(
		1.0 if cuts.x > 0.0 else 0.0, 1.0 if cuts.y > 0.0 else 0.0,
		1.0 if cuts.z > 0.0 else 0.0, 1.0 if cuts.w > 0.0 else 0.0)
	var pts := chamfer(inner, inner_cuts)
	var colors := PackedColorArray()
	for v in pts:
		colors.append(GLASS_TOP.lerp(GLASS_BOTTOM, clampf((v.y - inner.position.y) / maxf(inner.size.y, 1.0), 0.0, 1.0)))
	ci.draw_polygon(pts, colors)
	# Highlight facet.
	var a := inner.position + Vector2(inner_cuts.x, 0.0)
	var b := inner.position + Vector2(inner.size.x * 0.55, 0.0)
	var c := inner.position + Vector2(0.0, inner.size.y * 0.6)
	if inner_cuts.x > 0.0:
		c = inner.position + Vector2(0.0, maxf(inner_cuts.x, inner.size.y * 0.6))
	ci.draw_colored_polygon(PackedVector2Array([a, b, c]), Color(1, 1, 1, 0.045))


## A parallelogram leaning to the right by `slant` pixels; bars use it for the angular look.
static func slanted(x0: float, x1: float, y0: float, y1: float, slant: float) -> PackedVector2Array:
	return PackedVector2Array([Vector2(x0 + slant, y0), Vector2(x1 + slant, y0), Vector2(x1, y1), Vector2(x0, y1)])


## A diamond of half-size `r` around `at`.
static func diamond(at: Vector2, r: float) -> PackedVector2Array:
	return PackedVector2Array([at + Vector2(0, -r), at + Vector2(r, 0), at + Vector2(0, r), at + Vector2(-r, 0)])


## Text with a hard dark drop shadow so it stays readable over any scene.
static func text(ci: CanvasItem, at: Vector2, s: String, size: int, color: Color,
		align: HorizontalAlignment = HORIZONTAL_ALIGNMENT_LEFT, width: float = -1.0) -> void:
	var f := font()
	ci.draw_string(f, at + Vector2(1.5, 1.5), s, align, width, size, SHADOW)
	ci.draw_string(f, at, s, align, width, size, color)
