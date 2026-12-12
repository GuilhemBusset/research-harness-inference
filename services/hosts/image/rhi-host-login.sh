# The agent hosts' login script (docs/design/agent-hosts.md, sections 4.3 and 6.3), installed as
# /etc/profile.d/rhi-host-login.sh. /etc/profile sources it in every login shell, of sh as of
# bash, and the line install.sh appends to /etc/bash.bashrc in every interactive bash that is not
# a login shell. It is sourced, inside the shell itself: so it is POSIX sh, sets no shell option,
# never runs `exit`, and prints nothing.
#
# In an interactive shell, once per shell, it:
# - exports RHI_API_KEY with what `rhi token` prints, the host's own key, which OpenCode's entry
#   reads. The key opens nothing beyond what the host already holds and ends with the host, so
#   a host may keep it in its shells where a student's own machine must not. When `rhi token`
#   fails or prints nothing, the variable is left as it was;
# - runs `rhi harness on codex` when nothing, no file and no link, is at the path of Codex's
#   profile `rhi` (rhi_cli.harness.codex_profile). The enrolment cannot write that profile: it
#   names the default pool's model, which the gateway tells only once the host's key is
#   recorded. A profile that is there, whatever it holds, is the student's, and is left alone.
#
# Each command reads /dev/null, prints nothing (the key `rhi token` prints is taken into the
# variable) and is sent SIGINT after 5 seconds, which lets the CLI put back a file it was
# writing; a failure is silent, and the next login tries again. The profile's path is looked at
# by a shell started for it, which sees CODEX_HOME as the CLI does: only when it is exported.
# A login bash sources this file twice (/etc/profile sources /etc/bash.bashrc first): the shell
# variable rhi_host_login_done, never exported, makes the second time do nothing, and a shell
# started from this one, which does not inherit it, runs the commands again. A shell that is not
# interactive runs nothing here.
#
# It is written for the shells the image starts: no variable read-only, no option set before it,
# and tracing off (docs/design/agent-hosts.md, section 4.3). What the shell itself would say while
# it runs them, a warning about what a command printed among others, goes to /dev/null too.

{
case $- in
*i*)
  if [ -z "${rhi_host_login_done+set}" ]; then
    rhi_host_login_done=1
    if rhi_host_login_key="$(timeout --signal=INT 5 rhi token </dev/null 2>/dev/null)" && [ -n "$rhi_host_login_key" ]; then
      RHI_API_KEY=$rhi_host_login_key
      export RHI_API_KEY
    fi
    unset rhi_host_login_key
    timeout --signal=INT 5 /bin/sh -c 'p="${CODEX_HOME:-$HOME/.codex}/rhi.config.toml"; [ -e "$p" ] || [ -L "$p" ] || exec rhi harness on codex' </dev/null >/dev/null 2>&1 || :
  fi
  ;;
esac
} 2>/dev/null
