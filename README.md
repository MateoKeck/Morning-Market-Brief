# Morning Market Brief

A one-page read of the market before the open, built automatically every weekday.

It answers the questions an equity salesperson needs answered before the first call of the day:
where are stocks leaning, what are rates doing, how nervous is the market, what is moving in
semiconductors, and what are the stories everyone will be talking about.

**What is on the page**

| Section | What it shows |
| --- | --- |
| The 30-second read | Four or five plain sentences you could say out loud, with a button that copies them as a client note |
| Futures | S&P 500, Nasdaq 100, Dow and Russell 2000 futures: where stocks are leaning before the open |
| Major indexes | Where the S&P 500, Nasdaq, Dow and Russell 2000 finished the latest session |
| Treasury yields | The 2, 5, 10 and 30-year yields, the move in basis points, the 2-year to 10-year gap, and the yield curve |
| Volatility | The VIX on a calm-to-fear scale, with its one-month trend |
| Dollar, oil, gold, bitcoin | The rest of the picture in four lines |
| Semiconductors | NVIDIA, AMD, TSMC, Intel, Broadcom and Qualcomm: last price, the day's move, the pre-market move and a one-month chart, plus the SOX index |
| Earnings today | The largest companies reporting |
| Top stories and semiconductor headlines | The newest market stories and chip-sector news, linked to the source |

## Today's brief

<!-- BRIEF:START -->
The first brief appears here after the first run.
<!-- BRIEF:END -->

## How it runs

GitHub runs `brief.py` on a schedule (see `.github/workflows/brief.yml`). Nothing needs to be left switched on.

| When (Pacific) | What happens |
| --- | --- |
| About 6:05 am, weekdays | The morning brief is built before the 6:30 am open and posted as an issue in this repo, which is the daily notification |
| About 9:05 am and 1:05 pm | The page is refreshed mid-session and after the close |

Each build updates the page (`docs/index.html`), the brief as text (`brief.md`) and the latest numbers
(`data/latest.json`). The morning build also saves a dated copy of the page (`docs/archive/`) and of the numbers
(`data/history/`), which later builds that day leave alone, so there is a record of every morning.

## Run it yourself

It needs Python 3.9 or later and nothing else. The tests run on 3.11 and 3.12.

```
python3 brief.py            # build the brief, then open docs/index.html
python3 brief.py --print    # only print it
python3 brief.py --check    # also show which data sources answered
python3 -m unittest discover -s tests    # the tests, which need no network
```

## Change what it follows

Edit `watchlist.json` to change the semiconductor names. The next build picks it up.

## Get it by email as well

The script can send the brief from a Gmail account each morning. Add three repository secrets
(Settings, Secrets and variables, Actions):

| Secret | Value |
| --- | --- |
| `SMTP_USER` | The Gmail address to send from |
| `SMTP_PASS` | A Gmail app password for that account (not the normal password) |
| `EMAIL_TO` | Where to send it. Leave it out to send to yourself |

## Where the data comes from

Quotes come from Yahoo Finance, with CNBC as the second source if Yahoo does not answer.
Treasury yields fall back to the US Treasury's own daily figures, then to FRED. Headlines come from
public news feeds. Every source is optional: if one fails, that line shows "n/a" and the footer says what is missing.

Prices can be delayed by 15 minutes or more. This is a study tool, not investment advice.
