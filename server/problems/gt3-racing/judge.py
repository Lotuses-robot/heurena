#!/usr/bin/env python3

import json
import os
import queue
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from rpc_client import CompileFailed, Sandbox, Violation


def flat_name(relative):
    return relative.replace("/", "__")


PROTOCOL_VERSION = 1
CONTROL_HZ = 100
SUBSTEPS = 10
MAX_PLAYER_LINE = 512
MAX_RUNNER_LINE = 4096
OBS_FIELDS = 72
REPLAY_STRIDE = 10
SIM_VERSION = "gt3-d2-1"
MAX_SCORE = 20000
JUDGE_DEADLINE_SECONDS = 55.0

OBS_TICK = 0
OBS_SIM_MS = 1
OBS_LAP = 2
OBS_STATUS = 3
OBS_X = 4
OBS_Y = 5
OBS_YAW = 6
OBS_VX = 7
OBS_VY = 8
OBS_YAW_RATE = 9
OBS_STEER = 10
OBS_GEAR = 11
OBS_TARGET_GEAR = 12
OBS_ENGINE = 13
OBS_FUEL = 14
OBS_S = 15
OBS_T = 16
OBS_HEADING = 17
OBS_CURVATURE = 18
OBS_SURFACE = 49
OBS_LAST_LAP_MS = 66
OBS_BEST_LAP_MS = 67
OBS_LAST_VALID = 68
OBS_OUT = 69
OBS_COLLIDED = 70
OBS_RESET = 71

TUNING_ORDER = (
    "rear_wing_rad",
    "front_ride_height_m",
    "rear_ride_height_m",
    "spring_scale",
    "front_anti_roll_scale",
    "rear_anti_roll_scale",
    "differential_scale",
    "front_brake_bias",
    "tire_pressure_pa",
    "fuel_mass_kg",
)

TUNING_SCALES = {
    "rear_wing_rad": 1000000.0,
    "front_ride_height_m": 1000000.0,
    "rear_ride_height_m": 1000000.0,
    "spring_scale": 10000.0,
    "front_anti_roll_scale": 10000.0,
    "rear_anti_roll_scale": 10000.0,
    "differential_scale": 10000.0,
    "front_brake_bias": 10000.0,
    "tire_pressure_pa": 1.0,
    "fuel_mass_kg": 1000.0,
}

WEATHER_PRESETS = {
    "dry": {
        "air_temperature_k": 288.15,
        "air_pressure_pa": 101325.0,
        "relative_humidity": 0.50,
        "wind_speed_mps": 0.0,
        "wind_heading_rad": 0.0,
        "rain_rate_mps": 0.0,
        "road_temperature_k": 303.15,
        "road_wetness": 0.0,
        "road_mu_scale": 1.0,
    },
    "rain": {
        "air_temperature_k": 288.15,
        "air_pressure_pa": 101325.0,
        "relative_humidity": 0.90,
        "wind_speed_mps": 0.0,
        "wind_heading_rad": 0.0,
        "rain_rate_mps": 2.5e-6,
        "road_temperature_k": 290.15,
        "road_wetness": 0.75,
        "road_mu_scale": 1.0,
    },
}

SCENARIOS = {
    "20261201": {
        "track": "monza",
        "weather": "dry",
        "laps": 3,
        "start": "standing",
        "start_speed_mps": 0.0,
        "max_ticks": 70000,
        "reference_lap_seconds": None,
    },
    "20261202": {
        "track": "monza",
        "weather": "rain",
        "laps": 3,
        "start": "standing",
        "start_speed_mps": 0.0,
        "max_ticks": 90000,
        "reference_lap_seconds": 148.074,
    },
}

RESOURCE_PREFIX = "resources__"
TRACK_RESOURCE = "resources/tracks/real/{}.json"
SIM_CORE_RESOURCE = "resources/sim_core.cpp"
CAR_SLUG = "porsche_911_gt3_r_992"
CAR_RESOURCE = "resources/cars/porsche_911_gt3_r_992.json"
CAR_FILE = flat_name(CAR_RESOURCE)
CAR_DISPLAY = "Porsche_911_GT3_R_992"
SCHEMA_RESOURCE = "resources/tuning_schema.json"
REFERENCE_RESOURCE = "resources/reference_laps.json"

EVENT_KINDS = {"gate", "out_of_bounds", "collision", "reset", "fuel_empty", "timeout"}


class ProtocolError(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class JudgeError(Exception):
    pass


def read_timeout(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0.0:
        raise JudgeError("evaluation deadline exceeded before simulator read")
    return max(0.5, min(25.0, remaining))


def zero_outcome(reason, tag, detail=None):
    result = {"score": 0, "reason": reason, "tags": [tag]}
    if detail:
        result["detail"] = detail[:1000]
    return result


def fnv1a64(path):
    value = 14695981039346656037
    with open(path, "rb") as stream:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            for byte in chunk:
                value = ((value ^ byte) * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return f"{value:016x}"


def weather_units(preset):
    return [
        round(preset["air_temperature_k"] * 1000.0),
        round(preset["air_pressure_pa"]),
        round(preset["relative_humidity"] * 1000000.0),
        round(preset["wind_speed_mps"] * 1000000.0),
        round(preset["wind_heading_rad"] * 1000.0),
        round(preset["rain_rate_mps"] * 1000000000.0),
        round(preset["road_temperature_k"] * 1000.0),
        round(preset["road_wetness"] * 1000000.0),
        round(preset["road_mu_scale"] * 1000000.0),
    ]


def load_schema(schema_file):
    with open(schema_file, encoding="utf-8") as stream:
        data = json.load(stream)
    parameters = data["parameters"]
    if set(parameters) != set(TUNING_ORDER):
        raise JudgeError("tuning schema fields do not match the protocol")
    ranges = []
    for name in TUNING_ORDER:
        entry = parameters[name]
        scale = TUNING_SCALES[name]
        minimum = entry["minimum"]
        maximum = entry["maximum"]
        default = entry["default"]
        if not (minimum <= default <= maximum):
            raise JudgeError("tuning schema default outside range")
        ranges.append(
            (
                name,
                int(round(minimum * scale)),
                int(round(maximum * scale)),
                int(round(default * scale)),
                scale,
                minimum,
                maximum,
            )
        )
    rake = float(data["maximum_absolute_rake_m"])
    if rake < 0.0:
        raise JudgeError("tuning schema has a negative rake limit")
    return ranges, rake


def load_public_reference(reference_file, track, weather_name):
    with open(reference_file, encoding="utf-8") as stream:
        data = json.load(stream)
    for entry in data["entries"]:
        if entry["track"] == track and entry["weather"] == weather_name:
            return float(entry["reference_lap_seconds"])
    raise JudgeError("reference lap missing for the public seed")


def required_path(staged, relative):
    try:
        return staged[relative]
    except KeyError as error:
        raise JudgeError("missing flattened resource: " + flat_name(relative)) from error


def materialise_resources(workdir, source_dir):
    staged = {}
    for flat in sorted(source_dir.glob(RESOURCE_PREFIX + "*")):
        relative = flat.name.replace("__", "/")
        parts = relative.split("/")
        if parts[0] != "resources" or any(part in ("", ".", "..") for part in parts):
            raise JudgeError("invalid flattened resource name: " + flat.name)
        target = workdir / relative
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(flat, target)
        except OSError as error:
            raise JudgeError(f"resource staging failed: {flat.name}: {error}") from error
        staged[relative] = target
    return staged


def resolve_scenario(seed, staged):
    scenario = dict(SCENARIOS[seed])
    scenario["track_resource"] = TRACK_RESOURCE.format(scenario["track"])
    scenario["track_file"] = flat_name(scenario["track_resource"])
    scenario["track_path"] = required_path(staged, scenario["track_resource"])
    scenario["car_path"] = required_path(staged, CAR_RESOURCE)
    scenario["schema_path"] = required_path(staged, SCHEMA_RESOURCE)
    scenario["sim_core_path"] = required_path(staged, SIM_CORE_RESOURCE)
    scenario["include_dir"] = scenario["sim_core_path"].parent / "core"
    reference = scenario["reference_lap_seconds"]
    if reference is None:
        reference = load_public_reference(
            required_path(staged, REFERENCE_RESOURCE),
            scenario["track"],
            scenario["weather"],
        )
    scenario["reference_lap_seconds"] = float(reference)
    return scenario


class Runner:
    def __init__(self, executable, track_file, car_file, schema_file, workdir):
        self._stderr_path = workdir / "runner.stderr"
        self._stderr = open(self._stderr_path, "w", encoding="utf-8")
        self._process = subprocess.Popen(
            [str(executable), track_file, car_file, schema_file],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._stderr,
            text=True,
            encoding="utf-8",
            bufsize=1,
        )
        self._lines = queue.Queue()
        self._reader = threading.Thread(target=self._pump, daemon=True)
        self._reader.start()

    def _pump(self):
        try:
            for line in self._process.stdout:
                self._lines.put(line.rstrip("\r\n"))
        finally:
            self._lines.put(None)

    def _stderr_tail(self):
        self._stderr.flush()
        try:
            return self._stderr_path.read_text(encoding="utf-8", errors="replace")[-800:]
        except OSError:
            return ""

    def send(self, text):
        if self._process.poll() is not None:
            raise JudgeError("simulator exited before command: " + self._stderr_tail())
        try:
            self._process.stdin.write(text + "\n")
            self._process.stdin.flush()
        except OSError as error:
            raise JudgeError(f"simulator write failed: {error}") from error

    def read(self, timeout):
        try:
            line = self._lines.get(timeout=timeout)
        except queue.Empty as error:
            raise JudgeError("simulator output timed out") from error
        if line is None:
            raise JudgeError("simulator exited: " + self._stderr_tail())
        if len(line) > MAX_RUNNER_LINE:
            raise JudgeError("simulator line too long")
        if line.startswith("ERROR"):
            raise JudgeError(line)
        return line

    def close(self):
        if self._process.poll() is None:
            try:
                self._process.stdin.close()
            except OSError:
                pass
            self._process.terminate()
            try:
                self._process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._process.kill()
                self._process.wait()
        self._stderr.close()


def compile_runner(workdir, sim_core, include_dir, deadline):
    executable = workdir / ("gt3_runner.exe" if os.name == "nt" else "gt3_runner")
    command = [
        "g++",
        "-O2",
        "-std=c++17",
        "-fno-fast-math",
        "-ffp-contract=off",
        "-I",
        str(include_dir),
        "-o",
        str(executable),
        str(sim_core),
    ]
    timeout = max(1.0, min(60.0, deadline - time.monotonic()))
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise JudgeError(f"simulator compile failed: {error}") from error
    if completed.returncode != 0:
        message = (completed.stderr or completed.stdout or "").strip()
        raise JudgeError("simulator compile failed: " + message[-800:])
    if not executable.exists():
        raise JudgeError("simulator executable was not produced")
    return executable


def parse_ints(parts, start, reason):
    try:
        return [int(value) for value in parts[start:]]
    except ValueError as error:
        raise ProtocolError(reason) from error


def parse_observation(line, prefix, expected_tick, laps):
    parts = line.split()
    if len(parts) != OBS_FIELDS + 1 or parts[0] != prefix:
        raise JudgeError(f"malformed {prefix} line")
    try:
        values = [int(value) for value in parts[1:]]
    except ValueError as error:
        raise JudgeError(f"malformed {prefix} values") from error
    if len(values) != OBS_FIELDS or values[OBS_TICK] != expected_tick:
        raise JudgeError("simulator observation tick mismatch")
    if values[OBS_STATUS] not in (0, 1, 2):
        raise JudgeError("simulator observation status out of range")
    if not 0 <= values[OBS_LAP] <= laps:
        raise JudgeError("simulator observation lap out of range")
    if values[OBS_GEAR] < 1 or values[OBS_GEAR] > 6 or values[OBS_TARGET_GEAR] < 1 or values[OBS_TARGET_GEAR] > 6:
        raise JudgeError("simulator observation gear out of range")
    if values[OBS_SURFACE] not in (0, 1, 2):
        raise JudgeError("simulator observation surface out of range")
    for index in (OBS_LAST_VALID, OBS_OUT, OBS_COLLIDED, OBS_RESET):
        if values[index] not in (0, 1):
            raise JudgeError("simulator observation flag out of range")
    return values


def build_handshake(seed, scenario, info, schema, rake):
    length_mm, samples, gate_count = info[0], info[1], info[2]
    gates = info[3:]
    if gate_count < 2 or len(gates) != gate_count:
        raise JudgeError("simulator returned an invalid gate list")
    weather = WEATHER_PRESETS[scenario["weather"]]
    lines = [
        f"GT3-RACE {PROTOCOL_VERSION}",
        f"SEED {seed}",
        f"TRACK {scenario['track']} {length_mm} {samples} {gate_count} {scenario['track_file']}",
        "GATES " + " ".join(str(gate) for gate in gates),
        "WEATHER " + " ".join(str(value) for value in weather_units(weather)),
        f"CAR 0 {CAR_SLUG} {CAR_DISPLAY} {CAR_FILE}",
    ]
    for index, (name, minimum, maximum, default, scale, _, _) in enumerate(schema):
        lines.append(f"TUNE {index} {name} {minimum} {maximum} {default} {int(round(scale))}")
    lines.append(f"RAKE {int(round(rake * 1000000.0))}")
    lines.append(f"CONTROL {CONTROL_HZ} {SUBSTEPS} {scenario['laps']}")
    lines.append(f"START {scenario['start']} {int(round(scenario['start_speed_mps'] * 1000.0))}")
    lines.append("GO")
    return lines


def read_player_lines(player, count):
    lines = []
    for _ in range(count):
        line = player.read_line(MAX_PLAYER_LINE)
        if line is None:
            raise ProtocolError("player_eof")
        line = line.rstrip("\r")
        if len(line) > MAX_PLAYER_LINE:
            raise ProtocolError("player_line_too_long")
        lines.append(line)
    return lines


def parse_handshake(replies, schema, rake):
    car_parts = replies[0].split()
    if len(car_parts) != 2 or car_parts[0] != "CAR":
        raise ProtocolError("car_format")
    car = parse_ints(car_parts, 1, "car_format")[0]
    if car != 0:
        raise ProtocolError("unknown_car")
    tire_parts = replies[1].split()
    if len(tire_parts) != 2 or tire_parts[0] != "TIRE" or tire_parts[1] not in ("dry", "wet"):
        raise ProtocolError("tire_format")
    tire = tire_parts[1]
    setup_parts = replies[2].split()
    if len(setup_parts) != len(schema) + 1 or setup_parts[0] != "SETUP":
        raise ProtocolError("setup_format")
    setup_units = parse_ints(setup_parts, 1, "setup_format")
    if len(setup_units) != len(schema):
        raise ProtocolError("setup_format")
    setup = []
    for index, (_, minimum, maximum, _, scale, _, _) in enumerate(schema):
        value = setup_units[index]
        if value < minimum or value > maximum:
            raise ProtocolError("setup_range")
        setup.append(value / scale)
    if abs(setup[2] - setup[1]) > rake + 1e-9:
        raise ProtocolError("setup_rake")
    ready_parts = replies[3].split()
    if len(ready_parts) != 1 or ready_parts[0] != "READY":
        raise ProtocolError("ready_format")
    return car, tire, setup_units, setup


def parse_control(line):
    parts = line.split()
    if len(parts) != 5 or parts[0] != "CTL":
        raise ProtocolError("control_format")
    values = parse_ints(parts, 1, "control_format")
    throttle, brake, steer, gear = values
    if throttle < 0 or throttle > 1000 or brake < 0 or brake > 1000 or steer < -1000 or steer > 1000:
        raise ProtocolError("control_range")
    if gear < 0 or gear > 6:
        raise ProtocolError("control_range")
    return values


def read_runner_summary(runner, deadline):
    events = []
    laps = []
    summary = None
    while True:
        line = runner.read(read_timeout(deadline))
        parts = line.split()
        if not parts:
            continue
        if parts[0] == "EVENT":
            if len(parts) != 5 or parts[1] not in EVENT_KINDS:
                raise JudgeError("malformed simulator event")
            try:
                step, gate, forward = (int(value) for value in parts[2:])
            except ValueError as error:
                raise JudgeError("malformed simulator event") from error
            events.append(
                {
                    "kind": parts[1],
                    "step": step,
                    "gate": gate,
                    "forward": bool(forward),
                }
            )
        elif parts[0] == "LAP":
            if len(parts) != 5:
                raise JudgeError("malformed simulator lap")
            try:
                values = [int(value) for value in parts[1:]]
            except ValueError as error:
                raise JudgeError("malformed simulator lap") from error
            laps.append(
                {
                    "number": values[0],
                    "start_step": values[1],
                    "finish_step": values[2],
                    "valid": bool(values[3]),
                }
            )
        elif parts[0] == "SUMMARY":
            if len(parts) != 6:
                raise JudgeError("malformed simulator summary")
            try:
                summary = tuple(int(value) for value in parts[1:])
            except ValueError as error:
                raise JudgeError("malformed simulator summary") from error
            break
        else:
            raise JudgeError("unexpected simulator line: " + line[:120])
    return events, laps, summary


def frame_of(state, control):
    return [
        state[OBS_TICK],
        state[OBS_X],
        state[OBS_Y],
        state[OBS_YAW],
        state[OBS_VX],
        control[0],
        control[1],
        control[2],
        control[3],
        state[OBS_S],
    ]


def build_replay(seed, scenario, tire, setup, events, laps, frames, score, best_ms, car_path):
    return {
        "format": "gt3-replay/1",
        "simulator": {
            "version": SIM_VERSION,
            "track_hash": fnv1a64(scenario["track_path"]),
            "car_hash": fnv1a64(car_path),
        },
        "seed": seed,
        "track": scenario["track"],
        "weather": WEATHER_PRESETS[scenario["weather"]],
        "car": CAR_SLUG,
        "tire": tire,
        "tuning": dict(zip(TUNING_ORDER, setup)),
        "start": scenario["start"],
        "laps_requested": scenario["laps"],
        "score": score,
        "best_lap_ms": best_ms,
        "laps": laps,
        "events": events,
        "frames_hz": CONTROL_HZ // REPLAY_STRIDE,
        "frames": frames,
    }


def evaluate(box, seed, scenario, workdir, deadline):
    runner = None
    player = None
    frames = []
    try:
        executable = compile_runner(workdir, scenario["sim_core_path"], scenario["include_dir"], deadline)
        if time.monotonic() >= deadline:
            raise JudgeError("evaluation deadline exceeded")
        runner = Runner(executable, str(scenario["track_path"]), str(scenario["car_path"]),
                        str(scenario["schema_path"]), workdir)
        if time.monotonic() >= deadline:
            raise JudgeError("evaluation deadline exceeded")
        weather = WEATHER_PRESETS[scenario["weather"]]
        runner.send("SCENARIO " + " ".join(str(value) for value in weather_units(weather)))
        info_parts = runner.read(read_timeout(deadline)).split()
        if len(info_parts) < 4 or info_parts[0] != "INFO":
            raise JudgeError("simulator did not return track info")
        try:
            info = [int(value) for value in info_parts[1:]]
        except ValueError as error:
            raise JudgeError("simulator returned malformed track info") from error
        schema, rake = load_schema(scenario["schema_path"])
        handshake = build_handshake(seed, scenario, info, schema, rake)
        try:
            player = box.spawn("a")
        except CompileFailed as error:
            stderr = getattr(error, "stderr", "") or ""
            return {
                "score": 0,
                "reason": "compile_failed",
                "tags": ["compile_failed"],
                "compileFailed": {"a": stderr[:2000]},
            }
        player.write("\n".join(handshake) + "\n")
        replies = read_player_lines(player, 4)
        try:
            _, tire, _, setup = parse_handshake(replies, schema, rake)
        except ProtocolError as error:
            try:
                player.write(f"REJECT {error.reason}\n")
            except Violation:
                pass
            return zero_outcome(error.reason, "invalid")
        player.write("READY\n")
        start_values = (
            [0 if tire == "dry" else 1]
            + [int(round(value * 1000000.0)) for value in setup]
            + [
                scenario["laps"],
                0 if scenario["start"] == "standing" else 1,
                int(round(scenario["start_speed_mps"] * 1000.0)),
                scenario["max_ticks"],
            ]
        )
        runner.send("START " + " ".join(str(value) for value in start_values))
        state = parse_observation(runner.read(read_timeout(deadline)), "READY", 0, scenario["laps"])
        if state[OBS_STATUS] != 0:
            raise JudgeError("simulator started in a terminal state")
        while True:
            if time.monotonic() > deadline:
                raise JudgeError("evaluation deadline exceeded")
            player.write("OBS " + " ".join(str(value) for value in state) + "\n")
            if state[OBS_STATUS] != 0:
                break
            line = player.read_line(MAX_PLAYER_LINE)
            if line is None:
                return zero_outcome("player_eof", "invalid")
            control = parse_control(line.rstrip("\r"))
            if state[OBS_TICK] % REPLAY_STRIDE == 0:
                frames.append(frame_of(state, control))
            runner.send("STEP " + " ".join(str(value) for value in control))
            state = parse_observation(runner.read(read_timeout(deadline)), "STATE", state[OBS_TICK] + 1, scenario["laps"])
        completed = state[OBS_STATUS] == 1
        try:
            player.write(f"END {1 if completed else 0} {state[OBS_BEST_LAP_MS]}\n")
        except Violation:
            pass
        try:
            player.kill()
        except Exception:
            pass
        try:
            player.wait()
        except Exception:
            pass
        player = None
        runner.send("END")
        events, laps, summary = read_runner_summary(runner, deadline)
        _steps, lap_count, valid_count, best_ms, summary_completed = summary
        if len(laps) != lap_count:
            raise JudgeError("simulator lap list mismatch")
        if lap_count != state[OBS_LAP]:
            raise JudgeError("simulator lap count mismatch")
        if (summary_completed == 1) != completed:
            raise JudgeError("simulator completion mismatch")
        valid_laps = [lap for lap in laps if lap["valid"]]
        if len(valid_laps) != valid_count:
            raise JudgeError("simulator valid lap count mismatch")
        if valid_laps:
            computed_best = min(lap["finish_step"] - lap["start_step"] for lap in valid_laps)
            if computed_best != best_ms:
                raise JudgeError("simulator best lap mismatch")
        elif best_ms != 0:
            raise JudgeError("simulator best lap mismatch")
        if completed and best_ms > 0 and valid_count > 0:
            best_seconds = best_ms / 1000.0
            score = min(MAX_SCORE, int(round(10000.0 * scenario["reference_lap_seconds"] / best_seconds)))
            reason = "ok"
            tags = ["ok"]
        elif completed:
            score = 0
            reason = "no_valid_lap"
            tags = ["no_valid_lap"]
        else:
            score = 0
            reason = "dnf"
            tags = ["dnf"]
        replay = build_replay(seed, scenario, tire, setup, events, laps, frames, score, best_ms, scenario["car_path"])
        return {"score": score, "reason": reason, "tags": tags, "data": {"replay": replay}}
    except ProtocolError as error:
        return zero_outcome(error.reason, "invalid")
    except Violation as error:
        kind = getattr(error, "kind", "violation")
        return zero_outcome("player_" + str(kind), "invalid")
    finally:
        if player is not None:
            try:
                player.kill()
            except Exception:
                pass
            try:
                player.wait()
            except Exception:
                pass
        if runner is not None:
            try:
                runner.close()
            except Exception:
                pass


def main():
    deadline = time.monotonic() + JUDGE_DEADLINE_SECONDS
    with open("heurena.json", encoding="utf-8") as stream:
        seed = str(json.load(stream)["seed"])
    box = Sandbox()
    workdir = None
    try:
        if seed not in SCENARIOS:
            outcome = zero_outcome("unknown_seed", "judge_error")
        else:
            workdir = Path(tempfile.mkdtemp(prefix="gt3-"))
            staged = materialise_resources(workdir, Path.cwd())
            scenario = resolve_scenario(seed, staged)
            outcome = evaluate(box, seed, scenario, workdir, deadline)
    except JudgeError as error:
        outcome = zero_outcome("simulator_error", "judge_error", detail=str(error))
    except ProtocolError as error:
        outcome = zero_outcome(error.reason, "invalid")
    except Violation as error:
        kind = getattr(error, "kind", "violation")
        outcome = zero_outcome("player_" + str(kind), "invalid")
    finally:
        if workdir is not None:
            shutil.rmtree(workdir, ignore_errors=True)
    box.finish(outcome)
    return 0


main()
