// Grass (see grass.gdshaderinc) without the dithered tips, for the parts of the blades that
// are solid anyway (GrassField splits them off). With nothing to dither, the GPU can skip the
// blades hidden behind others before shading them, which carpets of grass depend on.
shader_type spatial;
render_mode diffuse_lambert, specular_disabled, cull_back;

#include "res://materials/grass.gdshaderinc"
