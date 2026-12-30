class_name AnimationThrottle
extends RefCounted
## Saves working out a creature's animation when it wouldn't show. Posing a skeleton from
## script is most of what a creature costs, and physics ticks 120 times a second. Near the
## camera it's posed every tick; farther off every other or every fourth tick; and hardly
## ever out of view. Only the pose waits: the creature still thinks and moves every tick.
##
## Each creature keeps one, asks due() every tick, and when it says so animates by `delta`
## and `moved`, which add up what the ticks in between skipped:
##     if _throttle.due(self, delta, moved):
##         _animate(_throttle.delta, _throttle.moved)

## Closer than NEAR (m) it's every tick, up to FAR every other tick, and past that every fourth.
const NEAR := 15.0
const FAR := 60.0
## Ticks between poses out of view (its shadow may still show, so it doesn't stop altogether).
const UNSEEN_TICKS := 12
## Out of view: further round from straight ahead than this (the cosine; wider than the
## screen's edges at the widest FOV), by at least MARGIN (m) for the creature's own size.
const VIEW_EDGE := 0.2
const MARGIN := 4.0

## Time and distance since the last pose, for the creature to animate by.
var delta := 0.0
var moved := 0.0
var _posed := false

## The camera, looked up once a tick for every creature.
static var _tick := -1
static var _has_camera := false
static var _eye := Vector3.ZERO
static var _ahead := Vector3.FORWARD


## Whether to pose `body` this tick, `tick_delta` seconds and `tick_moved` meters on from the
## last. `always` poses it every tick, as when it's fighting the player.
func due(body: Node3D, tick_delta: float, tick_moved := 0.0, always := false) -> bool:
	if _posed:
		delta = 0.0
		moved = 0.0
	delta += tick_delta
	moved += tick_moved
	# Spread over the ticks by its id, so they don't all fall on the same one.
	_posed = always or (Engine.get_physics_frames() + body.get_instance_id()) % _ticks(body) == 0
	return _posed


## Whether `body` is well out of the camera's view (and not right by it).
static func unseen(body: Node3D) -> bool:
	return _ticks(body) == UNSEEN_TICKS


static func _ticks(body: Node3D) -> int:
	if Engine.get_physics_frames() != _tick:
		_tick = Engine.get_physics_frames()
		var camera := body.get_viewport().get_camera_3d()
		_has_camera = camera != null
		if camera:
			_eye = camera.global_position
			_ahead = -camera.global_basis.z
	if not _has_camera:
		return 1
	var off := body.global_position - _eye
	var distance := off.length()
	if distance < NEAR:
		return 1
	if off.dot(_ahead) < distance * VIEW_EDGE - MARGIN:
		return UNSEEN_TICKS
	return 2 if distance < FAR else 4
