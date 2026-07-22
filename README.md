# cielo-breezctl

Command-line control for **Cielo Breez** smart AC controllers (sold under brands
like **MrCool SmartHVAC**) from your PC. Turn the unit on/off, set temperature,
mode, and fan speed straight from a terminal.

```
$ breez on
Den: power -> on
  now: on | cool 72F | fan low

$ breez temp 70
Den: temp -> 70
  now: on | cool 70F | fan low
```

> **Unofficial.** Not affiliated with or endorsed by Cielo or MrCool. It uses the
> same account/device API the official app does. Protocol based on the
> [bodyscape/cielo_home](https://github.com/bodyscape/cielo_home) Home Assistant
> integration.

## Setup

Needs Python 3 and `aiohttp`:

```
py -m pip install aiohttp
```

Copy the example config and add your Cielo / MrCool app login:

```
copy breez_config.example.json breez_config.json
```

```json
{
  "email": "you@example.com",
  "password": "your-password"
}
```

That's it. The first command logs in and caches a token in `breez_token.json`,
then auto-refreshes it forever. Both files are gitignored.

## Commands

```
breez list                 list devices on the account
breez status               show power, mode, temp, fan, and room temperature
breez on                   turn on
breez off                  turn off
breez temp 72              set target temperature
breez mode cool            cool | heat | dry | fan | auto
breez fan high             low | medium | high | auto
breez swing pos1           auto | pos1 | pos2 | pos3
```

Add `--device "Name"` to target a specific unit if you have more than one.

## Note: this is cloud control

Cielo Breez controllers have no documented local (LAN) protocol. Commands go
through Cielo's servers, the same as the phone app, so you need internet and your
account login. There's no firmware flashing or account bypass here.

## License

MIT.
