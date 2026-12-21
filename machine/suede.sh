# Lets `suede start` and `suede go` change this terminal's folder, which no program can do for the shell it runs in.
# For zsh and bash. `suede config terminal off` takes the line that loads it out of your startup file.
function suede {
  # `status` belongs to zsh, so the exit code has another name.
  local suede_move_to suede_folder suede_code
  suede_move_to=$(command mktemp "${TMPDIR:-/tmp}/suede-move.XXXXXX") || return
  SUEDE_MOVE_TO=$suede_move_to command suede "$@"
  suede_code=$?
  suede_folder=$(command cat "$suede_move_to")
  command rm -f "$suede_move_to"
  if [ -n "$suede_folder" ]; then
    builtin cd -- "$suede_folder" || return
  fi
  return $suede_code
}
