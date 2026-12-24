"""Hardware depth and face-ID pass for the projected CAD triangle batch."""
import logging
import os
import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np


_SHADER = """
struct Vertex {
    @builtin(position) pos: vec4f,
    @location(0) depth: f32,
    @location(1) @interpolate(flat) face: f32,
};
@vertex fn vs(@location(0) point: vec4f, @location(1) face: f32) -> Vertex {
    return Vertex(vec4f(point.xyz, 1.0), point.w, face);
}
@fragment fn fs(in: Vertex) -> @location(0) vec2f {
    return vec2f(in.depth, in.face);
}
"""
_lock = threading.Lock()
_renderer = None
_failed = False
_description = "CPU"
_startup = None


def description():
    return _description


def warm_up():
    """Compile the pipeline off the GUI thread. The first frames can use the CPU."""
    global _startup
    if _startup is not None or _renderer is not None or _failed or os.environ.get("ORANGECIRCUIT_CPU_3D") == "1":
        return
    from .cabinet_depth import CabinetDepthBuffer
    target = CabinetDepthBuffer(8, 8, (0, 0, 0), track_faces=True)
    pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="cabinet-gpu")
    _startup = pool.submit(_render, target, np.array([[[0,0,1],[0,8,1],[8,0,1]]]), np.array([0]))
    pool.shutdown(wait=False)


def ranked(adapters):
    priority = {"DiscreteGPU": 0, "IntegratedGPU": 1, "Other": 2}
    return sorted((a for a in adapters if a.info["adapter_type"] in priority),
                  key=lambda a: (priority[a.info["adapter_type"]],
                                 a.info["backend_type"] not in ("Vulkan", "D3D12", "Metal")))


class Renderer:
    def __init__(self, adapter):
        self.device = dev = adapter.request_device_sync()
        shader = dev.create_shader_module(code=_SHADER)
        self.pipeline = dev.create_render_pipeline(
            layout="auto", vertex=dict(module=shader, entry_point="vs", buffers=[dict(
                array_stride=20, attributes=[
                    dict(shader_location=0, offset=0, format="float32x4"),
                    dict(shader_location=1, offset=16, format="float32")])]),
            primitive=dict(topology="triangle-list", cull_mode="none"),
            depth_stencil=dict(format="depth32float", depth_write_enabled=True, depth_compare="less"),
            fragment=dict(module=shader, entry_point="fs", targets=[dict(format="rg32float")]))
        self.size = None
        self.buffer = None
        self.capacity = 0
        self.name = f"{adapter.info['device']} · {adapter.info['backend_type']}"

    def render(self, width, height, triangles, face_ids):
        import wgpu
        dev = self.device
        size = (width, height, 1)
        if self.size != size:
            self.color = dev.create_texture(size=size, format="rg32float",
                usage=wgpu.TextureUsage.RENDER_ATTACHMENT | wgpu.TextureUsage.COPY_SRC)
            self.z = dev.create_texture(size=size, format="depth32float", usage=wgpu.TextureUsage.RENDER_ATTACHMENT)
            self.size = size
        vertices = np.empty((*triangles.shape[:2], 5), dtype=np.float32)
        vertices[:, :, 0] = triangles[:, :, 0] * (2 / width) - 1
        vertices[:, :, 1] = 1 - triangles[:, :, 1] * (2 / height)
        z = triangles[:, :, 2]
        low, high = z.min(), z.max()
        vertices[:, :, 2] = (z - low) * (.98 / max(high - low, 1e-6)) + .01
        vertices[:, :, 3] = z
        vertices[:, :, 4] = face_ids[:, None] + 1
        if self.capacity < vertices.nbytes:
            self.buffer = dev.create_buffer(size=vertices.nbytes,
                usage=wgpu.BufferUsage.VERTEX | wgpu.BufferUsage.COPY_DST)
            self.capacity = vertices.nbytes
        dev.queue.write_buffer(self.buffer, 0, vertices)
        encoder = dev.create_command_encoder()
        render = encoder.begin_render_pass(
            color_attachments=[dict(view=self.color.create_view(), clear_value=(0,0,0,0),
                                    load_op="clear", store_op="store")],
            depth_stencil_attachment=dict(view=self.z.create_view(), depth_clear_value=1.,
                                          depth_load_op="clear", depth_store_op="discard"))
        render.set_pipeline(self.pipeline)
        render.set_vertex_buffer(0, self.buffer)
        render.draw(len(face_ids) * 3)
        render.end()
        dev.queue.submit([encoder.finish()])
        raw = dev.queue.read_texture(dict(texture=self.color), dict(bytes_per_row=width * 8), size)
        return np.frombuffer(raw, dtype=np.float32).reshape(height, width, 2)


def rasterize(target, triangles, face_ids):
    if _failed or os.environ.get("ORANGECIRCUIT_CPU_3D") == "1":
        return False
    if _startup is not None and not _startup.done():
        return False
    return _render(target, triangles, face_ids)


def _render(target, triangles, face_ids):
    global _renderer, _failed, _description
    with _lock:
        if _failed:
            return False
        try:
            result = None
            if _renderer is None:
                import wgpu
                for adapter in ranked(wgpu.gpu.enumerate_adapters_sync()):
                    try:
                        candidate = Renderer(adapter)
                        result = candidate.render(target.width, target.height, triangles, face_ids)
                        _renderer = candidate
                        _description = candidate.name
                        break
                    except Exception:
                        logging.debug("3D adapter unavailable: %s", adapter.info, exc_info=True)
                if _renderer is None:
                    _failed = True
                    return False
            if result is None:
                result = _renderer.render(target.width, target.height, triangles, face_ids)
            depth, face = result[:, :, 0], result[:, :, 1]
            visible = (face > 0) & (depth < target.depth)
            target.faces[visible] = face[visible].astype(np.int32) - 1
            target.depth[visible] = depth[visible]
            return True
        except Exception:
            logging.debug("Using software 3D depth buffer", exc_info=True)
            _renderer, _failed, _description = None, True, "CPU"
            return False
