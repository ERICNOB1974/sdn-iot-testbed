#!/bin/bash

source "$(dirname "$0")/../common.sh"

if [ "$#" -ne 1 ]; then
  echo "Uso: $0 <mininet|controller>"
  exit 1
fi

case "$1" in
  mininet)
    echo "Probando Mininet + Open vSwitch..."

    "${COMPOSE[@]}" run --rm \
      mininet \
      mn --switch ovsbr --test pingall
    ;;
  controller)
    echo "Probando controlador..."

    "${COMPOSE[@]}" run --rm \
      --entrypoint /bin/sh \
      controller \
      -c '
        echo "Python:"
        python --version

        echo
        echo "Ryu:"
        ryu-manager --version

        echo
        echo "Dependencias:"
        pip freeze | grep -E "^(ryu|networkx|eventlet)=="
      '
    ;;
  *)
    echo "Uso: $0 <mininet|controller>"
    exit 1
    ;;
esac
