# ev-cost: ID.3 charging log and cost per km

Records every home charge and the car's odometer and battery level, takes charges made elsewhere and other costs from a phone form, and
works out kWh and cost per km and per 100 km. Python standard library and SQLite only, no build step.

| What | Where |
|---|---|
| Report | `http://192.168.69.225:8090/` (home network only, no login) |
| Code | `/opt/ev-cost` on the hive; the service `ev-cost` runs it in place as user `evcost` |
| Settings | `/etc/ev-cost/config.toml` (price, Home Assistant address); `systemctl restart ev-cost` after a change |
| Home Assistant token | `/etc/ev-cost/token`, set with `./set-token.sh` |
| Data and daily backups (14 kept) | `/var/lib/ev-cost` |

Install or update: `./install.sh`. Tests: `python3 -m unittest discover`.

## How the numbers work

- **Home charges** come from the charger's history in Home Assistant, read once a minute from the last sample seen.
  If the hive is off for less than about 10 days, nothing is lost.
- **kWh** is measured at the charger, so it includes charging losses and is higher than what the car shows.
- **Cost** is fixed when the energy is charged; a new price in the config doesn't change old charges. A home charge's
  cost can be corrected by hand.
- **Per km and per 100 km** count the energy charged plus the change in battery level, between the first and last time
  the car reported both its odometer and battery level (at least 50 km apart). Battery % become kWh at the charger
  using home charges where the car reported the level before and after (a rise of 10 % or more); until there is one,
  `battery_kwh` and `charging_efficiency` in the config. Battery energy is priced at the average price of all charges.
  Periods without battery levels fall back to the charges between the first and last odometer reading, which settles
  only over many charges. Monthly km assume steady driving between readings.
- **Odometer and battery level** come from the car through Home Assistant, 10 to 30 minutes late but with the time the
  car recorded them. Readings can still be typed in; one more than 50 km above a later reading from the car isn't used.
  The list shows the car's last reading of each day for a month, the CSV all days.
- **Battery** next to a charge is the level before and after it. It stays empty if the car didn't report it, or had
  already driven more than 5 km.
- **Other costs** (insurance, tyres...) are never mixed into the electricity figures.
- Deleted entries are only hidden (`deleted=1` in the database).

## License

MIT, see [LICENSE](LICENSE).
