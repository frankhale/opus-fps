// PS1-style surface shader for the palette-textured asset pack.
//  * vertex snapping: clip-space positions snap to the render's pixel grid (the "wobble")
//  * each snapped vertex keeps the depth of its face's true plane, so snapping can't make nearby
//    surfaces (windows on walls, trim, decals) z-fight and flicker. Don't write DEPTH per pixel
//    for this: it stops the GPU skipping hidden surfaces, up to half the cost of a frame
//  * affine texture mapping: UVs interpolate in screen space, like the PS1's GTE
//  * nearest-neighbour palette sampling, Gouraud (per-vertex) lighting, no specular
//  * baked vertex colors (ambient occlusion, ground contact shade, per-face variation, from
//    tools/generate_assets.py) multiply the palette color, like a PS1 game's baked lighting
shader_type spatial;
render_mode vertex_lighting, diffuse_lambert, specular_disabled, cull_back;

uniform sampler2D palette : source_color, filter_nearest, repeat_disable;
// Snapping grid relative to the render resolution: 1 = whole pixels (PS1-accurate),
// below 1 = coarser grid and more wobble, 0 = snapping off.
uniform float snap_scale : hint_range(0.0, 1.0) = 1.0;
// How many snap steps fit in one render pixel: 1 = whole pixels (PS1-accurate wobble),
// higher = finer steps and a steadier picture.
uniform float snap_detail : hint_range(1.0, 16.0) = 4.0;
uniform float affine_strength : hint_range(0.0, 1.0) = 1.0;
// Furthest the affine warp may move a UV, in texels. Real affine error grows with a
// face's size on screen; capping it keeps the PS1 texture swim without huge nearby
// faces collapsing into a flat, sliding smear.
uniform float affine_max_texels = 2.0;
uniform float emission_strength = 0.0;
// Tints the glow: below 1 in green and blue keeps a bright glow a deep, fiery orange
// rather than letting it wash out toward white.
uniform vec3 emission_tint = vec3(1.0);
// Multiplies the palette color; below 1 darkens a surface (e.g. the ground).
uniform float albedo_scale = 1.0;
// How much of the baked vertex shading shows: 0 = none, 1 = as baked.
uniform float baked_shading : hint_range(0.0, 1.0) = 1.0;
// Most the depth correction may move a vertex, as a fraction of its distance
// (plus 3 cm). Enough to settle coplanar decals; small enough that it can't open cracks.
uniform float depth_fix_slack = 0.01;
// Palette layout (8 x 4 swatches); used to keep affine UVs inside their swatch.
uniform vec2 swatch_grid = vec2(8.0, 4.0);

varying vec3 affine_uv;

void vertex() {
	vec3 view_pos = (MODELVIEW_MATRIX * vec4(VERTEX, 1.0)).xyz;
	vec4 clip = PROJECTION_MATRIX * vec4(view_pos, 1.0);
	// Orthographic cameras (e.g. shadow maps) get no wobble.
	bool ortho = PROJECTION_MATRIX[3][3] > 0.5;
	if (snap_scale > 0.0 && !ortho) {
		vec2 grid = VIEWPORT_SIZE * 0.5 * snap_scale * snap_detail;
		vec2 ndc = round(clip.xy / clip.w * grid) / grid;
		// Snapping moves a vertex sideways; keeping its depth would skew each face's depth
		// slightly differently, so nearly coplanar surfaces (windows on walls, trim) would
		// z-fight. So slide it along its face instead: to where the ray through the snapped
		// position meets the plane through the vertex. Only a little (depth_fix_slack), since
		// on faces seen edge-on the ray can meet the plane far away. Doing it here rather
		// than writing DEPTH per pixel lets the GPU skip hidden pixels before shading them.
		float w = clip.w;
		if (w > 0.05) {
			vec3 n = normalize(MODELVIEW_NORMAL_MATRIX * NORMAL);
			// The view ray through the snapped position, at unit view depth.
			vec3 ray = vec3((ndc + PROJECTION_MATRIX[2].xy) / vec2(PROJECTION_MATRIX[0][0], PROJECTION_MATRIX[1][1]), -1.0);
			float denom = dot(n, ray);
			if (abs(denom) > 1e-4) {
				float slack = w * depth_fix_slack + 0.03;
				w = max(clamp(dot(n, view_pos) / denom, w - slack, w + slack), 0.05);
			}
			// Depth is linear in view depth before the divide: z = -A * w + B.
			clip.z = -PROJECTION_MATRIX[2][2] * w + PROJECTION_MATRIX[3][2];
		}
		clip.xy = ndc * w;
		clip.w = w;
	}
	POSITION = clip;
	// Interpolating (uv * w, w) perspective-correctly and dividing per pixel cancels
	// the perspective correction, leaving the PS1's affine (screen-linear) mapping.
	affine_uv = vec3(UV * clip.w, clip.w);
}

void fragment() {
	vec2 uv = UV;
	if (affine_strength > 0.0) {
		vec2 limit = affine_max_texels / vec2(textureSize(palette, 0));
		vec2 offset = clamp(affine_uv.xy / affine_uv.z - UV, -limit, limit);
		// Keep the result inside the face's own swatch so colors never bleed.
		vec2 cell = floor(UV * swatch_grid);
		uv = clamp(UV + offset * affine_strength, (cell + 0.1) / swatch_grid, (cell + 0.9) / swatch_grid);
	}
	vec3 c = texture(palette, uv).rgb * albedo_scale;
	ALBEDO = c * mix(vec3(1.0), COLOR.rgb, baked_shading);
	ROUGHNESS = 1.0;
	METALLIC = 0.0;
	EMISSION = c * emission_tint * emission_strength;
}
