"""Interface every mass balance model adapter implements.

A model runs for one (glacier, forcing) combination ("run"). The adapter
owns the model state format; the package only moves states around through
:class:`~mb_live_monitor.state.store.StateStore` and asks the adapter
whether a state is plausible.

Mass balance is returned per elevation band as a DataArray with dims
``("time", "band")`` in kg m-2 per time step (positive = mass gain), from
which :mod:`mb_live_monitor.smb` derives the specific mass balance.
Components use the GlacierMIP4 names (``acc``, ``melt``, ``refreeze``, ...;
all positive); a dynamic model may add glacier-wide ``mass`` and ``area``.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date
from functools import cached_property
from pathlib import Path
from typing import Any, ClassVar

import pandas as pd
import xarray as xr

from ..config import GlacierConfig, RunConfig
from ..exceptions import ModelError, StateError
from ..glacier.elevation_bands import ElevationBands
from ..paths import GlacierPaths
from ..smb import COMPONENTS
from ..state.store import DateLike, StateStore

BAND = "band"
TIME = "time"


@dataclass
class RunResult:
    """Output of one model run over a period."""

    #: model state at the end of the period
    state: Any
    #: mass balance per band, dims ("time", "band"), kg m-2 per time step
    mb_bands: xr.DataArray
    #: GlacierMIP4 components (keys of :data:`mb_live_monitor.smb.COMPONENTS`),
    #: each with dims ("time",) glacier-wide or ("time", "band") per band,
    #: in the units of the component (kg m-2 per step for amounts), positive
    components: dict[str, xr.DataArray] = field(default_factory=dict)
    #: glacier mass (kg) per step, dynamic models only
    mass: xr.DataArray | None = None
    #: glacier area (m2) per step, dynamic models only (static: band area)
    area: xr.DataArray | None = None
    #: anything else worth logging (scalars), model specific
    diagnostics: dict[str, Any] = field(default_factory=dict)


class MassBalanceModel(ABC):
    """Base class of model adapters; subclasses register with the registry."""

    #: unique name, used in ``glacier.yml`` and directory names
    name: ClassVar[str]
    #: optional-dependency extra providing the model
    extra: ClassVar[str | None] = None
    description: ClassVar[str] = ""
    #: canonical forcing variables the model needs
    required_variables: ClassVar[frozenset[str]] = frozenset({"tas", "pr"})
    #: forcing time step the model consumes: ``"1D"`` or ``"1h"``
    forcing_step: ClassVar[str] = "1D"
    #: step of the model's output and of its runs: ``"1D"`` (daily models),
    #: ``"MS"`` (monthly, e.g. PyGEM), ``"YS"`` (annual). The pipeline runs
    #: the model only for complete steps and labels the output accordingly.
    time_step: ClassVar[str] = "1D"
    #: file suffix of saved states
    state_suffix: ClassVar[str] = ".nc"

    def __init__(
        self, run: RunConfig, glacier: GlacierConfig, paths: GlacierPaths
    ) -> None:
        if run.model != self.name:
            raise ModelError(
                f"run {run.key!r} is configured for model {run.model!r}, "
                f"but this adapter is {self.name!r}"
            )
        #: the (model, forcing) combination this instance serves
        self.run_config = run
        self.glacier = glacier
        self.paths = paths
        self.options: dict[str, Any] = dict(run.options)

    # ---------------------------------------------------------- locations

    @property
    def forcing_name(self) -> str:
        return self.run_config.forcing

    @property
    def run_key(self) -> str:
        return self.run_config.key

    @property
    def workdir(self) -> Path:
        return self.paths.workdir(self.name, self.forcing_name)

    @property
    def calibration_dir(self) -> Path:
        return self.paths.calibration_dir(self.name, self.forcing_name)

    @cached_property
    def state_store(self) -> StateStore:
        return StateStore(
            self.paths.state_dir(self.name, self.forcing_name),
            keep=self.glacier.retention.states,
            suffix=self.state_suffix,
        )

    @property
    def daily(self) -> bool:
        """True if the model consumes daily (not hourly) forcing."""
        return pd.Timedelta(self.forcing_step) >= pd.Timedelta("1D")

    # ---------------------------------------------------------- interface

    @abstractmethod
    def setup(self, bands: ElevationBands) -> None:
        """One-off preparation of ``workdir`` for this glacier (idempotent)."""

    @abstractmethod
    def initial_state(self, bands: ElevationBands, when: DateLike) -> Any:
        """A state valid at 00:00 UTC of ``when`` to start from (e.g. spin-up)."""

    @abstractmethod
    def load_state(self, path: Path) -> Any:
        """Read a state written by :meth:`save_state`."""

    @abstractmethod
    def save_state(self, state: Any, path: Path) -> None:
        """Write ``state`` to ``path`` (the store makes it atomic)."""

    @abstractmethod
    def check_state(self, state: Any) -> list[str]:
        """Plausibility problems of ``state`` (empty list = fine)."""

    @abstractmethod
    def run(
        self,
        state: Any,
        forcing: xr.Dataset,
        bands: ElevationBands,
        t0: pd.Timestamp,
        t1: pd.Timestamp,
    ) -> RunResult:
        """Run from ``state`` (valid at ``t0``) to ``t1`` with ``forcing``.

        ``forcing`` covers ``[t0, t1)`` in the model's ``time_step`` with the
        canonical variables in ``required_variables``.
        """

    # ------------------------------------------------------------ helpers

    def save_checked(self, state: Any, when: DateLike) -> Path:
        """Check ``state`` and store it for ``when``; raise if implausible."""
        problems = self.check_state(state)
        if problems:
            joined = "\n  - ".join(problems)
            raise StateError(
                f"{self.run_key}: state for {when} failed plausibility checks:"
                f"\n  - {joined}"
            )
        return self.state_store.save(when, lambda path: self.save_state(state, path))

    def load_latest(self, *, before: DateLike | None = None) -> tuple[date, Any] | None:
        """Newest valid stored state (optionally before a date), or None."""
        record = self.state_store.latest(before=before)
        if record is None:
            return None
        return record.date, self.load_state(record.path)

    @staticmethod
    def check_result(result: RunResult, bands: ElevationBands) -> RunResult:
        """Validate shapes and names of a :class:`RunResult` against ``bands``."""
        da = result.mb_bands
        if tuple(da.dims) != (TIME, BAND):
            raise ModelError(f"mb_bands must have dims ('time', 'band'), got {da.dims}")
        if da.sizes[BAND] != bands.n:
            raise ModelError(
                f"mb_bands has {da.sizes[BAND]} bands, glacier has {bands.n}"
            )
        n_time = da.sizes[TIME]
        for name, comp in result.components.items():
            if name not in COMPONENTS:
                raise ModelError(
                    f"unknown component {name!r}; use GlacierMIP4 names: "
                    + ", ".join(COMPONENTS)
                )
            if tuple(comp.dims) not in ((TIME,), (TIME, BAND)):
                raise ModelError(
                    f"component {name!r} must have dims ('time',) or "
                    f"('time', 'band'), got {comp.dims}"
                )
            if comp.sizes[TIME] != n_time:
                raise ModelError(
                    f"component {name!r} has {comp.sizes[TIME]} time steps, "
                    f"mb_bands has {n_time}"
                )
        for name, series in (("mass", result.mass), ("area", result.area)):
            if series is not None and (
                tuple(series.dims) != (TIME,) or series.sizes[TIME] != n_time
            ):
                raise ModelError(f"{name} must have dims ('time',) with {n_time} steps")
        return result
