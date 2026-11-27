# ECOWASTE - Smart Household Waste Collection, Recycling & Value Estimation

Flask + MySQL web app with exactly **three roles**: Household, Waste Collector, Recycler. There is no admin role, table or page.

## Quick start
```bash
pip install -r requirements.txt
mysql -u root -p < database.sql          # creates DB `ecowaste` (re-running resets all data)
export DB_PASSWORD=your_mysql_password   # Windows: set DB_PASSWORD=...  (also DB_USER / DB_HOST / DB_NAME)
flask --app app seed-demo                # optional demo accounts
python app.py                            # http://127.0.0.1:5000
```
Demo logins (password `Demo@1234`): `household@demo.com`, `collector@demo.com`, `recycler@demo.com`.
Set `SECRET_KEY` to a random value for anything beyond a demo.

## Demo script (3 browser windows / profiles)
1. **Household**: Estimator → Book Pickup (e.g. Plastic (PET), 5 kg) → Live Tracking.
2. **Collector**: Pickup Requests → Accept → My Pickups: *Start trip* → (optionally *Share my location*) → enter actual weight → *Mark Collected* → *Complete & pay*. Then My Stock → list the lot.
3. **Household**: Collection History → Receipt (print/download) → Rate the collector.
4. **Recycler**: Marketplace → Request purchase. **Collector**: Purchase Requests → Accept → *Delivered & paid*. Recycler: Transactions.

## How things work
- **Status flow**: Pending → Assigned → On the Way → Collected → Completed (plus Cancelled by household while pending).
- **Value**: `weight × price per kg`; price = latest row in `waste_prices` for the category. Final value is fixed at weighing time.
- **Payments are simulated** (sandbox): completing a pickup / order writes matching debit & credit rows in `transactions`. No real money moves.
- **Collector earnings** = marketplace sales received − payouts made to households.
- **Languages**: English/Tamil switcher uses a built-in dictionary in `static/js/app.js` (works offline, no API key). Add a language by adding a key to `I18N`. Navigation, home page and auth headings are translated; dashboard body text is English. The Google Translate API was not used because it needs a paid key.
- **Maps**: Leaflet + OpenStreetMap tiles (free). If tiles/CDN are unreachable the pages still work without the map.
- **Live tracking**: the collector's browser posts GPS every ≥10 s while sharing; the household page polls every 10 s and sees it only while status is *On the Way*.
- **Forgot password**: generates a 30-minute single-use link. With no email server, demo mode (`DEMO_SHOW_RESET_LINK=1`, default) shows the link on screen. Set it to `0` and add SMTP sending before real use.

## Security
Password hashing (Werkzeug), parameterised SQL everywhere, CSRF tokens on every POST, role checks on every blueprint, session cookies HttpOnly + SameSite, input validation server-side, no file uploads reach the server.

## Placeholders to replace
- `recycling_centres` seed rows are sample placeholders - add real centres.
- `waste_prices` history is sample data - insert new rows (new `effective_date`) to change live prices.
- Contact email on the home page.

## Structure
```
app.py  config.py  db.py  utils.py  database.sql  requirements.txt
routes/  auth.py household.py collector.py recycler.py
templates/  base.html dash.html _macros.html index/login/register/... household/ collector/ recycler/
static/  css/style.css  js/app.js  images/logo.svg
```
