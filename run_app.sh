#!/bin/bash
DIR=$(dirname `realpath $0`)
echo $DIR
pkill -f app.py
nohup $DIR/env/bin/python3 $DIR/app.py >$DIR/daemon.log 2>&1 &
