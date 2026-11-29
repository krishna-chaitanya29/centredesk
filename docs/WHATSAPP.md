# Optional WhatsApp messaging

Updated 2026-11-28. CentreDesk currently offers **manual WhatsApp drafts**, not an automated WhatsApp API connection. A centre can leave this feature off. It needs no API credential for local use and CentreDesk makes no WhatsApp API call.

## Set up a centre

1. Use a WhatsApp Business account on the centre's phone or WhatsApp Web. In **WhatsApp** inside the centre workspace, the owner enters that centre's number in international format and enables manual links. The number is public on the centre's fee page when enabled; CentreDesk does not verify number ownership or sign in to the account.
2. In **People → Edit**, save the recipient's phone. The owner records or withdraws their permission under **WhatsApp → Recipient permission** only after that person or guardian agreed to receive messages from this centre. Existing records default to not opted in. Staff must keep proof of consent outside the current app; this setting is a staff assertion, not a verified opt-in flow.
3. A finance user opens a receipt and selects **Open WhatsApp receipt draft**. The message contains the centre name, receipt number, invoice number and amount; it does not attach a PDF. It is offered only for a recipient with an opted-in, valid phone number.
4. An owner or manager opens **WhatsApp**, chooses an opted-in recipient, writes an announcement and previews it. Selecting **Open draft in WhatsApp** opens WhatsApp on the staff device. Check the signed-in sender and recipient and press **Send** there. To reach multiple people, repeat this for each person; there is no bulk send.

The public fee page can show **Ask the centre on WhatsApp** when the owner enables the number. This opens a chat to the centre. A number by itself does not provide automatic receipt, OTP or announcement delivery. Manual drafts are unsuitable for OTP authentication.

## Cost and reliability decision

The free-to-set-up path above uses [WhatsApp's official click-to-chat links](https://faq.whatsapp.com/5913398998672934/) and the centre's own app session. It does not use the paid Business Platform API, but staff must send each message manually. Standard internet or carrier costs can still apply.

For **automatic** receipts, OTPs and announcements, the recommended production path is [Meta's official Cloud API](https://developers.facebook.com/documentation/business-messaging/whatsapp/overview/), with each centre's own WhatsApp Business Account/phone-number ID, token, approved templates, opt-in records, billing and delivery-status webhooks. This is planned, not connected. Meta's [current pricing](https://developers.facebook.com/documentation/business-messaging/whatsapp/pricing) charges by delivered message category and recipient market. Business-initiated utility receipts, authentication OTPs and marketing announcements can incur charges. Service replies and some utility replies within a customer service window have free cases; check Meta's current terms for each use. CentreDesk cannot promise charge-free automated WhatsApp.

Open-source WhatsApp Web libraries such as [whatsapp-web.js](https://github.com/wwebjs/whatsapp-web.js/) and [Baileys](https://github.com/WhiskeySockets/Baileys) are unofficial. Their maintainers warn about blocking or incompatibility. CentreDesk does not use them for a paid multi-centre service. An open-source wrapper around WhatsApp does not remove Meta's official API fees or policies.

## Before automating

Select the provider/account model and get test credentials. Implement per-centre credential storage and rotation, approved template selection by purpose, consent evidence and opt-out, queued sends with idempotency, rate controls, delivery/failure webhooks, audit history and billing visibility. A hosted HTTPS callback endpoint is required. Never use a browser click or queued job as proof of delivery. Do not send an OTP through an announcement template or claim that a manual draft verifies identity.
