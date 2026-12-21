# Connecting a real WhatsApp number

The agent talks to the simulator by default. The same code talks to Meta when these variables change.
I have only run it against the simulator so far, not against a live number.

1. In [Meta for Developers](https://developers.facebook.com/documentation/business-messaging/whatsapp/get-started),
   create an app with the WhatsApp use case. Meta gives you a free test number that can message up to 5 phones you register.
2. Expose the agent over HTTPS, for example with `cloudflared tunnel --url http://localhost:8000`.
3. Start the agent with your own values:

   ```bash
   export MOSTRADOR_GRAPH_URL=https://graph.facebook.com/v26.0
   export MOSTRADOR_PHONE_NUMBER_ID=...   # WhatsApp > API Setup
   export MOSTRADOR_ACCESS_TOKEN=...      # a system user token; the one on the setup page expires quickly
   export MOSTRADOR_APP_SECRET=...        # App settings > Basic
   export MOSTRADOR_VERIFY_TOKEN=...      # any random string you choose
   export MOSTRADOR_ADMIN_TOKEN=...       # protects the operator console
   mostrador serve
   ```

   It refuses to start against Meta with the simulator's default secrets.
4. In the app's webhook settings, set the callback URL to `https://<your-host>/webhook`, paste the verify token,
   and subscribe to the `messages` field.

## Meta rules that shaped the design

| Rule | Source | What the code does |
|---|---|---|
| Free-form messages only within 24 hours of the customer's last message | [Error 131047](https://developers.facebook.com/documentation/business-messaging/whatsapp/support/error-codes) | Checks the window before sending. The operator gets a clear error and can send a template |
| Since 1 Oct 2026, 1,000 delivered service messages per number per month are free, then each is billed | [Pricing](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing/) | One reply per customer burst, and a usage counter fed by Meta's own status webhooks |
| Failed webhooks are retried for up to 7 days, so duplicates happen | [Webhooks](https://developers.facebook.com/documentation/business-messaging/whatsapp/webhooks/overview) | Stores each message id once |
| A general-purpose AI assistant can't be the main product on the platform | [Business Solution Terms](https://www.whatsapp.com/legal/business-solution-terms?lang=en) | The agent only handles the shop's business |
| Chat data can't be used to train general AI models | Same terms | Nothing is sent anywhere except the model server you configure |
