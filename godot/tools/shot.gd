extends SceneTree
## Dev tool: renders a level from a given spot and saves a PNG (what the player would see,
## PS1 filter included). Needs a window (not --headless):
##   Godot --path godot --script res://tools/shot.gd -- <level> <x> <y> <z> <yaw_deg> <pitch_deg> <out.png> [more shots...]
## Several shots can follow one another (6 arguments each); the level loads once.

const MAIN := preload("res://scenes/main.tscn")


func _initialize() -> void:
	var args := OS.get_cmdline_user_args()
	Main.level = args[0]
	root.size = Vector2i(1280, 720)
	var main := MAIN.instantiate()
	root.add_child(main)
	_run.call_deferred(main, args)


func _run(main: Node, args: PackedStringArray) -> void:
	var player := main.get_node("SubViewportContainer/SubViewport/World/Player")
	for i in 30:
		await process_frame
	player.set_physics_process(false)
	player.set_process(false)
	player.set_process_input(false)
	var i := 1
	while i + 5 < args.size():
		player.global_position = Vector3(float(args[i]), float(args[i + 1]), float(args[i + 2]))
		player.rotation.y = deg_to_rad(float(args[i + 3]))
		player.get_node("Head").rotation.x = deg_to_rad(float(args[i + 4]))
		for k in 20:
			await process_frame
		await RenderingServer.frame_post_draw
		root.get_texture().get_image().save_png(args[i + 5])
		i += 6
	quit()
