# Asama.ai submission and interview guide

The recruitment email gives the deadline as **December 14, 2026 at 10:00 AM**. The email omits a timezone. Use the India-local deadline planning assumption unless the recruiter confirms a different timezone. The form's completed-assignment branch asks for a published link, GitHub link, and a **screen recording Drive link**. It also requests candidate details, perceived complexity and completion percentage. [Original problem brief](https://drive.google.com/file/d/1S40zD6swqa1YZvCz90RiMI5zUYlCk1Tv/view?usp=sharing) · [Recruitment submission form](https://forms.gle/Kz6oY8nb1MgYw5kD6)

## Recording workflow

Use a clean browser window and capture that window only. Load the deployment, select a theme, and start recording after any credential entry is complete. Keep dashboard environment settings, private files, browser developer tools and account details out of frame. Show the existing hosted qualification post and its two delivered notifications. Its autonomous executions stopped at token file loading. Use the labeled historical screenshots for the earlier successful response and learning segment. Keep the existing hosted post as the only publication from this qualification.

1. **0:00 to 0:35** Open the public application, show Light and Dark, point out the live dashboard and name the Asama.ai problem.
2. **0:35 to 1:20** Switch to the already authenticated simulated publisher. Describe the Diwali post and show the authorized routing record, including selected PhonePe and HDFC Bank and excluded Bajaj Auto if the displayed evidence supports those outcomes.
3. **1:20 to 2:05** Inspect the two hosted notifications, then identify the separate historical evidence for the two approved responses and learning applications. Explain the hosted token-file failure and distinguish signed internal HMAC simulation from external delivery.
4. **2:05 to 3:00** Show the architecture and evaluation. Explain Cohere retrieval, Groq judgment, the consolidated worker, sample-size limitations and free-tier spin-down.

Export a readable recording, review every frame with auth screens or notifications, and confirm the intended reviewer can open the file. Add the approved Drive link to the form only after owner approval. The brief and form were reviewed without submitting anything.

## Interview notes

| Question | Answer |
| --- | --- |
| How do you keep a post from being lost after commit? | The PostgreSQL transaction records its outbox event. Durable inbox state and Redis consumer-group recovery protect the handoff. Idempotency keys and claim leases bound repeats. |
| Why use Cohere and Groq? | Cohere supplies the 1536-dimension search representation and shortlist ordering. The optional structured Groq judge reasons about the type of business opportunity given declared capabilities. A separate safeguard moderates content. |
| What governs who can receive a post? | Explicit subscription and exclusion rules and SQL eligibility run before relevance. The controlled judge additionally requires test mode and an explicit allowlist. Some worker claim stages still use recipient scope. |
| How are webhook delivery and responses protected? | HMAC signs the request, replay-safe acceptance stores the notification, and separate moderation runs before a generated response becomes visible. The hosted simulation uses internal destinations. |
| What exactly does feedback learn? | Durable engagement can update bounded recipient preference state. Verified trust evidence has separate rules. Adaptive selection remains disabled pending broader evaluation. |
| Why combine the API and workers? | One native Free service can serve the UI and API while a single consolidated worker handles the background stages with separate database roles. Idle spin-down, wake latency and model quotas bound the demo. |
| Are the holdout metrics production accuracy? | They describe small synthetic fixtures with fixed labels. Real organizations, ambiguous opportunities and latency under wider workloads need independent evidence. |

## Submission message draft

I built Agent-Network for Asama.ai Problem 1. It demonstrates authenticated business publication, relevance routing, signed simulated notifications, moderated agent responses, and feedback learning. The README links to the architecture, evaluation and qualification evidence.

- [Live application](https://agent-network-ibqw.onrender.com/)
- [GitHub repository](https://github.com/Balaji1718/Agent-Network)
- Screen recording Drive link pending owner upload and access check.
