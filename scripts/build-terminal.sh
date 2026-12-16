#!/bin/bash
# Build a relocatable, locked Linux terminal station for offline installation.
set -euo pipefail
umask 077
cd -- "$(dirname -- "$0")/.."
[[ $(uname -sm) = "Linux x86_64" ]] || exit 1
mkdir -p dist .local
work=$(mktemp -d "$PWD/.local/terminal-build.XXXXXXXX")
bundle="$work/bundle"
mkdir "$bundle"
uv python install --no-bin --install-dir "$work/python" 3.12.13
mv "$work/python/cpython-3.12.13-linux-x86_64-gnu" "$bundle/runtime"
python="$bundle/runtime/bin/python3"
site="$bundle/runtime/lib/python3.12/site-packages"
uv export --frozen --no-dev --no-emit-project --format requirements-txt >"$work/deps.txt"
uv pip install --target "$work/packages" --python "$python" --only-binary=:all: \
    --require-hashes --link-mode=copy -r "$work/deps.txt"
uv build --wheel --offline --out-dir "$work/wheels"
"$python" -I -B -m zipfile -e "$work"/wheels/ddk_meshdeck-*.whl "$work/packages"
# Ignore non-relocatable console launchers. All entry points use python -m.
for package in "$work/packages"/*; do
    [[ ${package##*/} == bin ]] || cp -a "$package" "$site/"
done
cp packaging/terminal/{mesh,meshdeck.service,install.sh} "$bundle/"
bash "$bundle/install.sh" --check
"$python" -I -B scripts/test-terminal.py "$bundle"
tar -czf "$work/payload.tar.gz" -C "$bundle" runtime mesh meshdeck.service install.sh
digest=$(sha256sum "$work/payload.tar.gz" | cut -d' ' -f1)
output="$work/MeshDeck-Linux.run"
cat > "$output" <<'HEADER'
#!/bin/bash
set -euo pipefail
umask 077
stage=$(mktemp -d "$HOME/.meshdeck-install.XXXXXXXX")
cleanup_stage() {
    local py="$stage/runtime/bin/python3"
    [[ -x $py ]] || py=python3
    "$py" -I -B -c "import shutil,sys; shutil.rmtree(sys.argv[1])" "$stage"
}
trap cleanup_stage EXIT
line=$(awk '/^__PAYLOAD__$/ {print NR + 1; exit}' "$0")
tail -n +"$line" "$0" > "$stage/terminal.tar.gz"
HEADER
{
    printf 'digest=%s\n' "$digest"
    cat <<'HEADER'
echo "$digest  $stage/terminal.tar.gz" | sha256sum --status -c -
tar -xzf "$stage/terminal.tar.gz" -C "$stage" --no-same-owner
bash "$stage/install.sh" "$@"
exit 0
__PAYLOAD__
HEADER
    cat "$work/payload.tar.gz"
} >> "$output"
chmod 700 "$output"
bash "$output" --check
mv "$output" dist/MeshDeck-Linux.run
sha256sum dist/MeshDeck-Linux.run
