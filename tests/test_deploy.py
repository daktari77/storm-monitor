"""Installazione: scambio delle versioni, ritorno automatico e coerenza dei file."""

import fcntl
import json
import os
import pty
import re
import shutil
import signal
import socket
import subprocess
import termios
from pathlib import Path

import pytest

DEPLOY = Path(__file__).resolve().parents[1] / "deploy"

# Al posto di systemctl: avvia davvero il server della versione in uso e registra i comandi.
FAKE_SYSTEMCTL = r"""#!/usr/bin/env bash
exec 9>&-
dir=$(dirname "$(readlink -f "$0")")
echo "$*" >> "$dir/calls"
running() { [[ -s $dir/pid ]] && kill -0 "$(<"$dir/pid")" 2>/dev/null; }
halt() {
  # -9: il server di prova eredita da install.sh i segnali ignorati.
  if running; then kill -9 "$(<"$dir/pid")"; fi
  while running; do sleep 0.05; done
  rm -f "$dir/pid"
}
case "$*" in
  "restart storm-monitor.service")
    halt
    [[ -e $dir/opt/storm-monitor/broken ]] && exit 0
    python3 -m http.server "$STORM_TEST_PORT" --bind 127.0.0.1 \
      --directory "$dir/opt/storm-monitor/www" > /dev/null 2>&1 &
    echo $! > "$dir/pid" ;;
  "disable --now storm-monitor.service") halt ;;
  "is-active --quiet storm-monitor.service") running ;;
  "show -p MainPID --value storm-monitor.service") running && cat "$dir/pid" || echo 0 ;;
  "show -p NRestarts"*) echo 0 ;;
  "is-active --quiet storm-kiosk.service") [[ ! -e $dir/kiosk-broken ]] ;;
esac
"""

# La costruzione vera scarica 170 MB: qui basta una cartella con il nome della versione.
FAKE_BUILD = r"""
source "$1"; shift
build() {
  mkdir -p "$1/www/api" "$1/deploy"
  echo "$VERSION" | tee "$1/version" > "$1/www/api/state"
  cp "$SOURCE"/deploy/*.service "$1/deploy/"
  if [[ $VERSION != *old* ]]; then cp "$SOURCE/deploy/storm-wifi.socket" "$1/deploy/"; fi
  if [[ $VERSION != *old* ]]; then cp "$SOURCE/deploy/storm-power.rules" "$1/deploy/"; fi
  cp "$STORM_TEST_DIR"/setup/*.py "$1/deploy/"
  if [[ $VERSION == *broken* ]]; then touch "$1/broken"; fi
}
check_build() { [[ $VERSION != *invalid* ]]; }
main "$@"
"""

# Al posto delle configurazioni vere: registra di essere partita, poi riesce, fallisce o si ferma.
FAKE_SETUP = r"""
import os, signal, sys
with open(os.path.join(os.environ["STORM_TEST_DIR"], "asked"), "a") as file:
    file.write("NAME\n")
if os.environ.get("SETUP") == "ctrl-c":
    os.killpg(0, signal.SIGINT)
    signal.pause()
sys.exit(os.environ.get("SETUP") == "fail")
"""


class Host:
    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.current = folder / "opt/storm-monitor"
        self.previous = folder / "opt/storm-monitor.prev"
        with socket.create_server(("127.0.0.1", 0)) as probe:
            self.port = probe.getsockname()[1]
        systemctl = folder / "systemctl"
        systemctl.write_text(FAKE_SYSTEMCTL)
        systemctl.chmod(0o755)
        (folder / "setup").mkdir()
        for name in ("eumetsat", "telegram"):
            script = folder / "setup" / f"{name}_setup.py"
            script.write_text(FAKE_SETUP.replace("NAME", name))

    def _command(self, *args: str) -> list[str]:
        return ["bash", "-c", FAKE_BUILD, "bash", str(DEPLOY / "install.sh"), *args]

    def _environment(self, version: str, setup: str = "") -> dict[str, str]:
        return os.environ | {
            "VERSION": version,
            "SETUP": setup,
            "STORM_TEST_DIR": str(self.folder),
            "STORM_TEST_PORT": str(self.port),
            # Con i test in parallelo il server di prova può partire lentamente; quando
            # è guasto, invece, l'attesa si consuma tutta.
            "STORM_TEST_TIMEOUT": "8" if "broken" in version else "30",
        }

    def install(self, *args: str, version: str = "") -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            self._command(*args),
            env=self._environment(version),
            capture_output=True,
            text=True,
            timeout=50,
            check=False,
        )

    def install_on_terminal(
        self, answers: str, *args: str, version: str, setup: str = ""
    ) -> tuple[int, str]:
        """Come install, ma da un terminale vero, dove Ctrl+C raggiunge tutto il gruppo."""
        ours, theirs = pty.openpty()
        with subprocess.Popen(
            self._command(*args),
            env=self._environment(version, setup),
            stdin=theirs,
            stdout=theirs,
            stderr=theirs,
            start_new_session=True,
            preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0),  # noqa: PLW1509
        ) as process:
            os.close(theirs)
            os.write(ours, answers.encode())
            output = b""
            try:
                while chunk := os.read(ours, 4096):
                    output += chunk
            except OSError:  # EIO: nessuno ha più il terminale aperto
                pass
            os.close(ours)
            code = process.wait(timeout=50)
        return code, output.decode()

    def asked(self) -> list[str]:
        file = self.folder / "asked"
        return file.read_text().splitlines() if file.exists() else []

    def version(self, folder: Path | None = None) -> str:
        return ((folder or self.current) / "version").read_text().strip()

    def running(self) -> bool:
        with socket.socket() as probe:
            return probe.connect_ex(("127.0.0.1", self.port)) == 0


@pytest.fixture
def host(tmp_path):
    host = Host(tmp_path)
    yield host
    pid = tmp_path / "pid"
    if pid.exists():
        os.kill(int(pid.read_text()), signal.SIGKILL)


def test_update_keeps_previous_and_rollback_swaps_back(host):
    first = host.install(version="1")
    assert first.returncode == 0, first.stderr
    assert not host.previous.exists()
    assert host.install(version="2").returncode == 0
    assert (host.version(), host.version(host.previous)) == ("2", "1")
    assert host.install("--rollback").returncode == 0
    assert (host.version(), host.version(host.previous)) == ("1", "2")
    assert host.running()


def test_failed_health_check_restores_running_version(host):
    host.install(version="1")
    host.install(version="2")
    result = host.install(version="3-broken")
    assert result.returncode != 0
    # La precedente buona resta disponibile: quella guasta non ne prende il posto.
    assert (host.version(), host.version(host.previous)) == ("2", "1")
    assert host.running()
    assert not host.current.with_name("storm-monitor.new").exists()


def test_invalid_build_never_touches_running_version(host):
    assert host.install(version="1").returncode == 0
    calls = (host.folder / "calls").read_text()
    result = host.install(version="2-invalid")
    assert result.returncode != 0
    assert host.version() == "1"
    assert "restart" not in (host.folder / "calls").read_text().removeprefix(calls)


def test_failed_first_install_leaves_nothing_behind(host):
    result = host.install(version="1-broken")
    assert result.returncode != 0
    assert not host.current.exists()
    assert not (host.folder / "units/storm-monitor.service").exists()
    assert not (host.folder / "polkit/50-storm-monitor.rules").exists()
    assert not (host.folder / "units/storm-wifi.socket").exists()


def test_power_permission_follows_the_running_version(host):
    rules = host.folder / "polkit/50-storm-monitor.rules"
    assert host.install(version="1-old").returncode == 0
    assert not rules.exists()
    assert host.install(version="2").returncode == 0
    assert rules.read_text() == (DEPLOY / "storm-power.rules").read_text()
    assert host.install("--rollback").returncode == 0
    assert not rules.exists()


def test_wifi_helper_follows_the_running_version(host):
    socket_unit = host.folder / "units/storm-wifi.socket"
    assert host.install(version="1-old").returncode == 0
    assert not socket_unit.exists()
    assert host.install(version="2").returncode == 0
    assert socket_unit.exists()
    assert (host.folder / "units/storm-wifi@.service").exists()
    assert host.install("--rollback").returncode == 0
    assert not socket_unit.exists()
    assert not (host.folder / "units/storm-wifi@.service").exists()


@pytest.mark.skipif(shutil.which("node") is None, reason="serve node")
def test_only_the_wifi_helper_may_touch_the_network():
    script = """
    const rules = [];
    globalThis.polkit = { addRule: (rule) => rules.push(rule), Result: { YES: "yes" } };
    eval(require("fs").readFileSync(process.argv[1], "utf8"));
    const nm = "org.freedesktop.NetworkManager.";
    const ids = ["wifi.scan", "network-control", "settings.modify.system", "settings.modify.own",
      "settings.modify.hostname", "reload", "enable-disable-wifi"].map((id) => nm + id);
    ids.push("org.freedesktop.login1.power-off");
    const granted = (user) =>
      ids.filter((id) => rules.some((rule) => rule({ id }, { user }) === "yes"));
    console.log(JSON.stringify(["storm", "storm-wifi", "storm-kiosk"].map(granted)));
    """
    result = subprocess.run(
        ["node", "-e", script, str(DEPLOY / "storm-power.rules")],
        capture_output=True,
        text=True,
        check=True,
        timeout=20,
    )
    nm = "org.freedesktop.NetworkManager."
    assert json.loads(result.stdout) == [
        ["org.freedesktop.login1.power-off"],
        [nm + "wifi.scan", nm + "network-control", nm + "settings.modify.system"],
        [],
    ]


def test_rollback_without_previous_is_refused(host):
    host.install(version="1")
    assert host.install("--rollback").returncode != 0
    assert host.version() == "1"
    assert host.running()


def test_every_locked_package_has_a_hash():
    lock = (DEPLOY / "requirements.lock").read_text()
    pinned = re.findall(r"^[a-z0-9-]+==\S+ \\\n    --hash=sha256:[0-9a-f]{64}$", lock, re.MULTILINE)
    assert len(pinned) == len(re.findall("==", lock)) > 0


def test_page_never_offers_translation():
    # Il riquadro di Chromium copriva «DATI FULMINI NON DISPONIBILI» sul monitor.
    page = (DEPLOY.parent / "storm_monitor/static/index.html").read_text()
    assert '<meta name="google" content="notranslate">' in page


def test_backend_never_trusts_proxy_headers():
    unit = (DEPLOY / "storm-monitor.service").read_text()
    assert "--no-proxy-headers" in unit
    assert "--forwarded-allow-ips" not in unit
    assert "Environment=FORWARDED_ALLOW_IPS" not in unit.replace("UnsetEnvironment", "Unset")


@pytest.mark.parametrize(
    ("listing", "expected"),
    [
        ("  1920x1080 px, 60.000000 Hz (preferred, current)\n", False),
        ("  1920x1080 px, 60.000000 Hz (preferred)\n  1024x600 px, 60.000000 Hz (current)\n", True),
    ],
)
def test_kiosk_recognises_current_mode(listing, expected):
    result = subprocess.run(
        ["bash", "-c", 'source "$1"; mode_is_current HDMI-A-1', "bash", DEPLOY / "kiosk.sh"],
        input=f'HDMI-A-1 "Monitor (HDMI-A-1)"\n  Modes:\n{listing}',
        text=True,
        check=False,
        timeout=10,
    )
    assert (result.returncode == 0) is expected


PANEL = """HDMI-A-1 "Pannello (HDMI-A-1)"
  Enabled: {}
  Modes:
    1024x600 px, 60.000000 Hz (current{})
"""
TV = """HDMI-A-2 "TV (HDMI-A-2)"
  Enabled: {}
  Modes:
    1920x1080 px, 60.000000 Hz (preferred{})
"""


def set_modes(tmp_path, *listings, output=""):
    """Comandi dati a wlr-randr da set_mode, chiamata una volta per ogni elenco di uscite."""
    (tmp_path / "wlr-randr").write_text(
        '#!/usr/bin/env bash\n'
        f'if (($#)); then echo "$*" >> {tmp_path}/calls; else cat {tmp_path}/now; fi\n'
    )
    (tmp_path / "wlr-randr").chmod(0o755)
    for i, listing in enumerate(listings):
        (tmp_path / f"list-{i}").write_text(listing)
    (tmp_path / "calls").touch()
    steps = "; ".join(
        f"cp {tmp_path}/list-{i} {tmp_path}/now; set_mode || exit 1" for i in range(len(listings))
    )
    subprocess.run(
        ["bash", "-c", f'source "$1"; {steps}', "bash", DEPLOY / "kiosk.sh"],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "STORM_OUTPUT": output},
        check=True,
        timeout=10,
    )
    return (tmp_path / "calls").read_text().splitlines()


def test_second_screen_plugged_in_later_is_turned_off(tmp_path):
    panel, tv = PANEL.format("yes", ""), TV.format("yes", ", current")
    # Anche se il secondo schermo compare per primo nell'elenco, la pagina non si sposta.
    assert set_modes(tmp_path, panel, tv + panel) == ["--output HDMI-A-2 --off"]


def test_chosen_output_wins_and_single_screen_is_left_alone(tmp_path):
    panel, tv = PANEL.format("yes", ""), TV.format("yes", ", current")
    calls = set_modes(tmp_path, panel + tv, output="HDMI-A-2")
    assert calls[0].startswith("--output HDMI-A-2 --on") and calls[1:] == ["--output HDMI-A-1 --off"]
    (tmp_path / "calls").unlink()
    assert set_modes(tmp_path, panel, panel) == []


def test_page_moves_only_while_its_screen_is_missing(tmp_path):
    panel, tv = PANEL.format("yes", ""), TV.format("yes", ", current")
    calls = set_modes(tmp_path, panel, tv, tv + panel)
    assert calls[0].startswith("--output HDMI-A-2 --on")
    assert calls[1:] == ["--output HDMI-A-2 --off"]


@pytest.mark.parametrize(("env", "expected"), [({}, "1"), ({"STORM_SCALE": "1.8"}, "1.8")])
def test_kiosk_page_scale(tmp_path, env, expected):
    for name, body in (("wlr-randr", "exit 1"), ("chromium", 'printf "%s\\n" "$@"')):
        (tmp_path / name).write_text(f"#!/usr/bin/env bash\n{body}\n")
        (tmp_path / name).chmod(0o755)
    # Con `sleep` che fallisce il controllo periodico dello schermo finisce subito.
    (tmp_path / "sleep").write_text("#!/usr/bin/env bash\nexit 1\n")
    (tmp_path / "sleep").chmod(0o755)
    result = subprocess.run(
        ["bash", str(DEPLOY / "kiosk.sh"), "--inside"],
        env={"PATH": f"{tmp_path}:/usr/bin:/bin", "RUNTIME_DIRECTORY": str(tmp_path), **env},
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert f"--force-device-scale-factor={expected}" in result.stdout.splitlines()


EUMETSAT = "deploy/eumetsat_setup.py"
TELEGRAM = "deploy/telegram_setup.py"


def test_first_install_runs_only_the_accepted_setup(host):
    code, output = host.install_on_terminal("s\nn\n", version="1")
    assert code == 0, output
    assert host.asked() == ["eumetsat"]
    assert f"sudo python3 {host.current}/{TELEGRAM}" in output
    assert f"sudo python3 {host.current}/{EUMETSAT}" not in output


def test_empty_or_unknown_answer_means_no(host):
    code, output = host.install_on_terminal("\nforse\n", version="1")
    assert code == 0, output
    assert host.asked() == []
    assert EUMETSAT in output and TELEGRAM in output


@pytest.mark.parametrize("setup", ["fail", "ctrl-c"])
def test_failed_setup_does_not_fail_the_install(host, setup):
    code, output = host.install_on_terminal("s\ns\n", version="1", setup=setup)
    assert code == 0, output
    assert host.asked() == ["eumetsat", "telegram"]
    assert EUMETSAT in output and TELEGRAM in output
    assert host.running()


def test_update_and_rollback_never_ask(host):
    host.install(version="1")
    for args, version in (((), "2"), (("--rollback",), "")):
        code, output = host.install_on_terminal("s\ns\n", *args, version=version)
        assert code == 0, output
        assert "[s/N]" not in output
    assert host.asked() == []


def test_without_terminal_only_prints_the_commands(host):
    result = host.install(version="1")
    assert result.returncode == 0
    assert "[s/N]" not in result.stdout + result.stderr
    assert EUMETSAT in result.stdout and TELEGRAM in result.stdout
    assert host.asked() == []


def test_screen_failure_on_first_install_still_prints_the_commands(host):
    (host.folder / "kiosk-broken").touch()
    code, output = host.install_on_terminal("s\ns\n", version="1")
    assert code == 3
    assert "[s/N]" not in output
    assert EUMETSAT in output and TELEGRAM in output


def test_headless_choice_survives_updates_until_screen(host):
    kiosk = host.folder / "units/storm-kiosk.service"

    def calls() -> str:
        return (host.folder / "calls").read_text()

    first = host.install("--headless", version="1")
    assert first.returncode == 0, first.stderr
    assert "ssh -N -L" in first.stdout
    assert host.install(version="2").returncode == 0
    assert host.install("--rollback").returncode == 0
    assert host.running()
    assert not kiosk.exists()
    assert "storm-kiosk" not in calls() and "getty" not in calls()

    assert host.install("--screen", version="3").returncode == 0
    assert kiosk.exists()
    assert "restart storm-kiosk.service" in calls()


def test_headless_removes_the_screen_page(host):
    assert host.install(version="1").returncode == 0
    assert host.install("--headless", version="2").returncode == 0
    assert not (host.folder / "units/storm-kiosk.service").exists()
    calls = (host.folder / "calls").read_text()
    assert "disable --now storm-kiosk.service" in calls
    assert "unmask --quiet getty@tty1.service" in calls
    assert host.running()


def test_guide_gives_the_real_install_command():
    guide = (DEPLOY.parent / "README.md").read_text()
    assert (
        "sudo apt install -y git && git clone https://github.com/daktari77/storm-monitor"
        " && sudo bash storm-monitor/deploy/install.sh"
    ) in guide
    assert (
        "git -C storm-monitor pull --ff-only && sudo bash storm-monitor/deploy/install.sh" in guide
    )
    for path in re.findall(r"\]\((?!https?:)([^)#]+)", guide):
        assert (DEPLOY.parent / path).exists(), path
