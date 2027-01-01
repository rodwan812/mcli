MCLI Launcher - Linux installer
===============================

Install from the folder containing install.sh and mcli:

  ./install.sh

(If your archive tool did not preserve executable permissions, run:
  sh install.sh )

Then open a NEW terminal and type:

  mcli

The installer copies mcli to /usr/local/bin/mcli and uses sudo only when
needed. Your launcher data is stored in ~/.local/share/mcli.

To uninstall:

  ./uninstall.sh

Uninstalling removes /usr/local/bin/mcli but keeps ~/.local/share/mcli.
