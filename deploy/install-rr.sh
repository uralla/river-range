#!/usr/bin/env bash
# Install a user-local command, never overwrite a different rr.
set -euo pipefail
repo=$(cd -- "$(dirname -- "$0")/.." && pwd)
[[ -x $repo/.start && $EUID != 0 ]]
dest=$HOME/.local/bin/rr
old=$(command -v rr || true)
if [[ -n "$old" && "$old" != "$dest" ]]; then
    echo "Имя rr уже занято: $old" >&2
    exit 1
fi
mkdir -p "$HOME/.local/bin"
tmp=$(mktemp "$HOME/.local/bin/.rr.XXXXXXXX")
trap 'rm -f -- "$tmp"' EXIT
printf '#!/usr/bin/env bash\nexec %q "$@"\n' "$repo/.start" >"$tmp"
chmod 755 "$tmp"
if [[ -e "$dest" || -L "$dest" ]]; then
    [[ -f $dest && ! -L $dest ]] && cmp -s "$tmp" "$dest" || { echo "Другой файл $dest"; exit 1; }
else
    ln "$tmp" "$dest"
fi
echo "Установлен $dest"
if [[ :$PATH: != *":$HOME/.local/bin:"* ]]; then
    echo 'Для текущего терминала выполните export PATH="$HOME/.local/bin:$PATH"'
fi
