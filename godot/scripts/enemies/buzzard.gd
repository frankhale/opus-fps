class_name Buzzard
extends CharacterBody3D
## The buzzard (assets/enemies/enemy_buzzard.glb): a brown raptor soaring in wide circles
## high in the sky. It's harmless, like the lovebird: no aggro ring, health or attack. It's
## solid to shots and stays off the minimap.
##
## It circles its node's spot (the point on the ground below the middle of its circle) at
## `altitude` above it, on a thermal: its radius and height drift slowly, so it swings in and
## out and rises and sinks rather than tracing a perfect ring. It banks into the turn, and
## its nose follows its climb and fall.
##
## Soaring, it holds its wings out in a shallow V, rocking them a little and curling the
## fingered tips up, with its head turned down to scan the ground below. Every so often
## (`flap_gap`) it gives a few slow wingbeats, then glides on again. It's animated
## procedurally on its rig (see enemy_buzzard in the asset generator).

const MODEL := preload("res://assets/enemies/enemy_buzzard.glb")
## Its shoulders' raise through a slow wingbeat: the top and bottom of the stroke (radians).
const STROKE_TOP := 0.75
const STROKE_BOTTOM := -0.5
## How high its wings are held soaring, as a shallow V (radians).
const SOAR_RAISE := 0.14
## How far it banks per radian a second of turning, and its steepest bank (radians).
const BANK := 7.0
const MAX_BANK := 0.5

## Scale of the model: the real bird is far too small to read from the ground.
@export var model_scale := 6.0
## Radius of its circle (m) and its height over the node (m).
@export var radius := 38.0
@export var altitude := 48.0
## Its speed along the circle (m/s).
@export var speed := 8.0
## Which way round it circles.
@export var clockwise := true
## Where it starts on the circle (radians).
@export var start_angle := 0.0
## Seconds between its bursts of wingbeats, and how many beats in one.
@export var flap_gap := Vector2(7.0, 16.0)
@export var flap_beats := Vector2i(3, 6)

var _center := Vector3.ZERO
var _angle := 0.0
var _t := 0.0
var _throttle := AnimationThrottle.new()
var _seed := Vector3.ZERO
var _yaw := 0.0
var _bank := 0.0
var _pitch := 0.0
var _last := Vector3.ZERO
## Wingbeats: the time to the next burst, the beats left in it, the cycle position and how
## far into flapping it is (0 soaring to 1 flapping).
var _gap := 0.0
var _beats_left := 0.0
var _phase := 0.0
var _flap := 0.0

var _model: Node3D
var _skeleton: Skeleton3D
var _bones := {}


func _ready() -> void:
	motion_mode = CharacterBody3D.MOTION_MODE_FLOATING
	collision_layer = Enemy.ENEMY_LAYER  # shots stop on it
	collision_mask = 0
	var shape := CollisionShape3D.new()
	var sphere := SphereShape3D.new()
	sphere.radius = 0.2 * model_scale
	shape.shape = sphere
	add_child(shape)

	_model = MODEL.instantiate()
	_model.scale = Vector3.ONE * model_scale
	_model.rotation.y = PI  # the model faces its +Z; this node faces -Z
	add_child(_model)
	# Kept out of the minimap's snapshot of the level, like the enemies.
	for g: GeometryInstance3D in _model.find_children("*", "GeometryInstance3D", true, false):
		g.layers = Enemy.ENEMY_VISUAL_LAYER
	var found := _model.find_children("*", "Skeleton3D", true, false)
	if not found.is_empty():
		_skeleton = found[0]
		for i in _skeleton.get_bone_count():
			_bones[_skeleton.get_bone_name(i)] = i

	_center = global_position
	_angle = start_angle
	_t = randf() * 100.0
	_seed = Vector3(randf() * TAU, randf() * TAU, randf() * TAU)
	_gap = randf_range(flap_gap.x * 0.3, flap_gap.y * 0.6)
	_place(0.0)
	_last = global_position


func _physics_process(delta: float) -> void:
	_t += delta
	var before := global_position
	_place(delta)
	var v := (global_position - before) / maxf(delta, 0.0001)
	var flat := Vector2(v.x, v.z)
	if flat.length() > 0.01:
		var yaw := atan2(-v.x, -v.z)  # this node faces -Z
		var turn := wrapf(yaw - _yaw, -PI, PI) / maxf(delta, 0.0001)
		_yaw = yaw
		_bank = lerpf(_bank, clampf(turn * BANK, -MAX_BANK, MAX_BANK), minf(delta * 2.0, 1.0))
		_pitch = lerpf(_pitch, atan2(v.y, flat.length()), minf(delta * 2.0, 1.0))
	rotation = Vector3(_pitch, _yaw, _bank)
	if _throttle.due(self, delta):
		_animate(_throttle.delta)


## Moves it along its circle: the thermal makes the radius and height wander.
func _place(delta: float) -> void:
	var r := radius * (1.0 + 0.12 * sin(_t * 0.11 + _seed.x) + 0.05 * sin(_t * 0.27 + _seed.y))
	_angle += (speed / r) * delta * (1.0 if clockwise else -1.0)
	var h := altitude + 0.1 * altitude * sin(_t * 0.07 + _seed.z) + 2.0 * sin(_t * 0.31 + _seed.x)
	global_position = _center + Vector3(cos(_angle) * r, h, sin(_angle) * r)


func _animate(delta: float) -> void:
	if not _skeleton:
		return
	# Bursts of slow wingbeats between long glides.
	_gap -= delta
	if _gap <= 0.0 and _beats_left <= 0.0:
		_beats_left = float(randi_range(flap_beats.x, flap_beats.y))
		_gap = randf_range(flap_gap.x, flap_gap.y)
	var flapping := _beats_left > 0.0
	_flap = move_toward(_flap, 1.0 if flapping else 0.0, delta * 1.5)
	if flapping:
		var step := delta * 1.5  # beats a second
		_phase += step
		_beats_left -= step
		if _beats_left <= 0.0:
			_beats_left = 0.0
	elif _flap < 0.05:
		_phase = 0.0
	var c := cos(TAU * _phase)
	var down := maxf(0.0, sin(TAU * _phase))
	var up := maxf(0.0, -sin(TAU * _phase))
	var f := _flap

	var rock := 0.05 * sin(_t * 0.9 + _seed.y)  # the wings rocking as it rides the air
	for side in ["l", "r"]:
		var s := 1.0 if side == "l" else -1.0
		var raise := lerpf(SOAR_RAISE + rock * s, lerpf(STROKE_BOTTOM, STROKE_TOP, (c + 1.0) * 0.5), f)
		_turn("wing_%s_0" % side, Quaternion(Vector3.BACK * s, raise)
			* Quaternion(Vector3.DOWN * s, (0.1 * down - 0.08 * up) * f))
		_turn("wing_%s_1" % side, Quaternion(Vector3.BACK * s, 0.08 * cos(TAU * (_phase - 0.1)) * f)
			* Quaternion(Vector3.DOWN * s, -0.25 * up * f))
		_turn("wing_%s_2" % side, Quaternion(Vector3.BACK * s, 0.2 * (1.0 - f) + 0.3 * cos(TAU * (_phase - 0.15)) * f)
			* Quaternion(Vector3.DOWN * s, -0.5 * up * f))
	# The tail fans a touch wider in a climb and tips with the beat; the head scans down.
	_turn("tail_0", Quaternion(Vector3.RIGHT, -0.1 * c * f - 0.15 * clampf(_pitch * 2.0, -1.0, 1.0)))
	_turn("tail_1", Quaternion(Vector3.RIGHT, -0.08 * c * f))
	_turn("head", Quaternion(Vector3.UP, 0.4 * sin(_t * 0.6 + _seed.x))
		* Quaternion(Vector3.RIGHT, 0.3 - 0.35 * clampf(_pitch * 2.0, -1.0, 1.0)))
	for side in ["l", "r"]:
		_turn("leg_%s" % side, Quaternion(Vector3.RIGHT, -0.9))  # feet tucked back under the tail


func _turn(bone_name: String, turn: Quaternion) -> void:
	var bone: int = _bones[bone_name]
	var g := _skeleton.get_bone_global_rest(bone).basis.get_rotation_quaternion()
	var rest := _skeleton.get_bone_rest(bone).basis.get_rotation_quaternion()
	_skeleton.set_bone_pose_rotation(bone, rest * (g.inverse() * turn * g))
