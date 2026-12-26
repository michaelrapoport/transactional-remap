import math


def _linspace(a: float, b: float, n: int) -> list:
    return [a + (b - a) * i / (n - 1) for i in range(n)]


def _interp_1d(x_tgt: list, x_src: list, y_src: list) -> list:
    out, j = [], 0
    last = len(x_src) - 1
    for xt in x_tgt:
        while j + 1 < len(x_src) and x_src[j + 1] < xt:
            j += 1
        if j >= last:
            out.append(y_src[-1])
        else:
            alpha = (xt - x_src[j]) / (x_src[j + 1] - x_src[j])
            out.append(y_src[j] + alpha * (y_src[j + 1] - y_src[j]))
    return out


def _trapz(y: list, x: list) -> float:
    return sum(0.5 * (y[i] + y[i + 1]) * (x[i + 1] - x[i]) for i in range(len(x) - 1))


def _l2_norm(v: list) -> float:
    return math.sqrt(sum(val * val for val in v))


def consistent_linear_1d(src_vals: list, n_target: int) -> list:
    return _interp_1d(
        _linspace(0.0, 1.0, n_target), _linspace(0.0, 1.0, len(src_vals)), src_vals
    )


def conservative_linear_1d(src_vals: list, n_target: int) -> list:
    x_src = _linspace(0.0, 1.0, len(src_vals))
    x_tgt = _linspace(0.0, 1.0, n_target)
    remapped = _interp_1d(x_tgt, x_src, src_vals)
    int_src, int_tgt = _trapz(src_vals, x_src), _trapz(remapped, x_tgt)
    if abs(int_tgt) > 1e-12:
        scale = int_src / int_tgt
        return [v * scale for v in remapped]
    pos_s, neg_s = [max(0.0, v) for v in src_vals], [min(0.0, v) for v in src_vals]
    pos_t, neg_t = [max(0.0, v) for v in remapped], [min(0.0, v) for v in remapped]
    ip_s, ip_t = _trapz(pos_s, x_src), _trapz(pos_t, x_tgt)
    in_s, in_t = _trapz(neg_s, x_src), _trapz(neg_t, x_tgt)
    sp = (ip_s / ip_t) if abs(ip_t) > 1e-12 else 1.0
    sn = (in_s / in_t) if abs(in_t) > 1e-12 else 1.0
    if (abs(ip_t) <= 1e-12 and ip_s > 1e-12) or (abs(in_t) <= 1e-12 and in_s < -1e-12):
        raise ValueError("Target mesh lost a signed component. Refine the mesh.")
    return [pos_t[i] * sp + neg_t[i] * sn for i in range(n_target)]


class FluidPMC:
    def __init__(self, n_nodes=128):
        self.x = _linspace(0.0, 1.0, n_nodes)
        self.state = [math.sin(math.pi * xi) * 100.0 for xi in self.x]

    def step(self, t: float, dt: float, disp_on_fluid: list) -> list:
        shock_gain = 12.5 if (t >= 0.19 and dt > 0.06) else 0.35
        self.state = [
            100.0 * math.sin(math.pi * self.x[i]) * (1.0 + 0.2 * t)
            + shock_gain * disp_on_fluid[i]
            for i in range(len(self.x))
        ]
        return self.state

    def restore(self, arr: list):
        self.state = list(arr)


class StructPMC:
    def __init__(self, n_nodes=80):
        self.x = _linspace(0.0, 1.0, n_nodes)
        self.state = [0.0] * n_nodes

    def step(self, t: float, dt: float, pressure_on_struct: list) -> list:
        stiffness = 8.0 / (1.0 + 0.5 * dt)
        self.state = [
            (pressure_on_struct[i] / stiffness)
            * (1.0 - 0.15 * math.cos(2.0 * math.pi * self.x[i]))
            for i in range(len(self.x))
        ]
        return self.state

    def restore(self, arr: list):
        self.state = list(arr)


def integral(values):
    return _trapz(values, _linspace(0, 1, len(values)))


def residual(current, previous):
    return _l2_norm([a - b for a, b in zip(current, previous, strict=True)]) / (
        _l2_norm(current) + 1e-12
    )
