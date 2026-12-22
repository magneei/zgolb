#!/usr/bin/env python3

import yaml
import asyncio
import aiohttp
import tsdb
from icecream import ic
from time import sleep
import watchdog
import os
import traceback

# Constants
WATCHDOG_TIMER = 180

with open("config.yaml") as f:
    config = yaml.load(f, Loader=yaml.FullLoader)

from gql import Client, gql
from gql.transport.aiohttp import AIOHTTPTransport
from gql.transport.websockets import WebsocketsTransport

# Select your transport with a defined url endpoint
transport = WebsocketsTransport(
    url="wss://websocket-api.tibber.com/v1-beta/gql/subscriptions",
    headers={"Authorization": config['tibber-token']},
)


def wdHandler():
    ic("No data received for time limit, quitting", WATCHDOG_TIMER)
    runstatus = False
    # sys.exit() in a Timer thread only ends the thread; kill the process so systemd restarts it
    os._exit(1)

wd = watchdog.Watchdog(WATCHDOG_TIMER, wdHandler)

client = None
runstatus = True


def main():
    # Create a GraphQL client using the defined transport
    client = Client(transport=transport, fetch_schema_from_transport=True)

    # Provide a GraphQL query
    query = gql(
        f"""
        subscription{{
            liveMeasurement(homeId:"{config['tibber-home-id']}"){{
                timestamp
                power
				voltagePhase1
				voltagePhase2
				voltagePhase3
				currentL1
				currentL2
				currentL3
            }}
        }}
    """
    )

    # Execute the query on the transport
    subgen = client.subscribe(query)

    for result in subgen:
        ic(result['liveMeasurement']['timestamp'])
        for value in ['power', 'voltagePhase1', 'voltagePhase2', 'voltagePhase3', 'currentL1', 'currentL2', 'currentL3' ]:
            ic(value,result['liveMeasurement'][value])
            tsdb.insert_ts("tibber",value,result['liveMeasurement'][value])

        wd.reset()


while True:
    try:
        main()
    except BaseException:
        # Any error, including Tibber closing the connection for a server restart. Kill the process at
        # once so systemd restarts it with a fresh connection: a normal exit would wait for the watchdog's
        # Timer thread, which lost about 3 minutes of meter data each time.
        traceback.print_exc()
        ic("Lost the data stream, quitting")
        os._exit(1)

    sleep(10)
