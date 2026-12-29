// The pack's grass (see grass.gdshaderinc), its tips thinning out in a dither.
shader_type spatial;
render_mode diffuse_lambert, specular_disabled, cull_back;

#define DITHERED_TIPS
#include "res://materials/grass.gdshaderinc"
