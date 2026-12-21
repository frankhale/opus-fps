class_name FacetPanel
extends Control
## A plain Faceted Glass panel (see FacetStyle) that other HUD pieces sit on.

## Corner cuts: top-left, top-right, bottom-right, bottom-left.
@export var cuts := Vector4(0.0, 0.0, 0.0, 22.0)
@export var rim := FacetStyle.RIM


func _ready() -> void:
	mouse_filter = Control.MOUSE_FILTER_IGNORE


func _draw() -> void:
	FacetStyle.draw_panel(self, Rect2(Vector2.ZERO, size), cuts, rim)
