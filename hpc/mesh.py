"""Distributed, contiguous nodal partitions. No rank needs an entire field."""

import numpy as np
from mpi4py import MPI


class Mesh:
    def __init__(self, comm, n):
        if n < comm.size:
            raise ValueError("Need at least one node per rank on each mesh")
        self.comm, self.n = comm, n
        self.bounds = np.arange(comm.size + 1, dtype=np.int64) * n // comm.size
        self.start, self.stop = self.bounds[comm.rank : comm.rank + 2]
        self.index = np.arange(self.start, self.stop)
        self.x = self.index / (n - 1)
        self.weights = np.full(len(self.x), 1 / (n - 1))
        self.weights[(self.index == 0) | (self.index == n - 1)] *= 0.5

    def integral(self, values):
        return self.comm.allreduce(float(self.weights @ values), op=MPI.SUM)


class Transfer:
    """Build a sparse request plan once, then exchange only double values."""

    def __init__(self, source, target, conservative):
        self.source, self.target, self.conservative = source, target, conservative
        comm = source.comm
        numerator = target.index * (source.n - 1)
        left = np.minimum(numerator // (target.n - 1), source.n - 2)
        self.alpha = numerator / (target.n - 1) - left
        # Sorted global indices are already grouped by the owning rank.
        needed = np.union1d(left, left + 1)
        self.left = np.searchsorted(needed, left)
        self.receive = np.diff(np.searchsorted(needed, source.bounds))
        self.send = np.empty_like(self.receive)
        comm.Alltoall(self.receive, self.send)
        requested = np.empty(self.send.sum(), dtype=np.int64)
        comm.Alltoallv(
            [needed, self.receive, MPI.INT64_T], [requested, self.send, MPI.INT64_T]
        )
        self.local = requested - source.start
        self.buffer = np.empty(len(needed))

    def __call__(self, values):
        self.source.comm.Alltoallv(
            [values[self.local], self.send, MPI.DOUBLE],
            [self.buffer, self.receive, MPI.DOUBLE],
        )
        a = self.buffer[self.left]
        out = a + self.alpha * (self.buffer[self.left + 1] - a)
        if not self.conservative:
            return out
        total = self.target.integral(out)
        if abs(total) > 1e-12:
            return out * (self.source.integral(values) / total)
        result = np.zeros_like(out)
        for sign in (1, -1):
            part = np.maximum(sign * out, 0)
            src = self.source.integral(np.maximum(sign * values, 0))
            dst = self.target.integral(part)
            if dst > 1e-12:
                result += sign * part * (src / dst)
            elif src > 1e-12:
                raise ValueError(
                    "Target mesh lost a signed component. Refine the mesh."
                )
        return result


def residual(comm, current, previous):
    delta = current - previous
    norms = np.array([delta @ delta, current @ current])
    comm.Allreduce(MPI.IN_PLACE, norms, op=MPI.SUM)
    return float(np.sqrt(norms[0]) / (np.sqrt(norms[1]) + 1e-12))
