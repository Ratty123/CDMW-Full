# Texture Domain

Owns texture profiles, workflow rules, planner policy, output semantics,
validation, and material authority predicates.

Keep DDS/PNG inspection, external tool execution, preview rendering, workspace
creation, and UI controls outside this package. Runtime texture work belongs in
`cdmw/core/texture_pipeline/`, services, and workers.

Related tests: `tests/test_texture_workflow_guardrails.py` and
`tests/test_texture_job_pipeline.py`.

`uv_wireframe_and_dilation.compute_uv_overlap` mirrors the overlap counter of
`cdmw_bake::UvGBuffer::build`: under the same top-left fill rule it counts the
triangles claiming each texel and returns how many texels two or more triangles
share, and how many a mirrored island shares. 3D PBR Paint, PBR Studio and the
`mesh_uv_overlap` AI tool report it. Tests: `tests/test_uv_overlap.py`.
