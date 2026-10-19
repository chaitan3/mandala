#!/bin/bash
DIR=$(dirname `realpath $0`)
echo $DIR
#exit 0
pkill -f mandala.py
nohup $DIR/env/bin/python3 $DIR/mandala.py >$DIR/daemon.log 2>&1 &
