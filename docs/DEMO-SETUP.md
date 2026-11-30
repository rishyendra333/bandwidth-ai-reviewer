# Demo setup: the Bandwidth Reviewer live on AWS

This gets `@<your-app-name> review` working on pull requests in `blast-radius-demo`, backed by the real AWS
pipeline, so you can show it to the Bandwidth team. It's written for a Mac and a personal or student AWS account. For
a real install in Bandwidth's account, use [INSTALL.md](INSTALL.md) instead.

Throughout, replace:
- `<your-github-user>` with the GitHub account that will own the demo App and the copy of `blast-radius-demo`
  (set `BWR_DEMO_REPO=<owner>/blast-radius-demo` if it's not the default owner in `scripts/demo-aws.sh`);
- `<your-aws-login>` with the IAM user or identity you sign in to AWS as. One helper script, `scripts/demo-aws.sh`, does the work. You run
it once per step; each time it says what it's doing, checks that it worked, and prints the next command.

- **Time:** about 2 hours, mostly waiting. Do it 1-2 days before the demo.
- **Cost:** about $1 a day while it's running, plus roughly $0.30-2 per review. The last step deletes it all.

## What it changes on your Mac

Almost nothing. Everything goes in one folder, `~/bwr-demo`, which you delete at the end.

| Touched | Not touched |
| --- | --- |
| `~/bwr-demo`: a private copy of Terraform, the AWS key for this demo, Terraform's working files, the demo's settings | Homebrew, macOS and the Command Line Tools: nothing is installed or updated |
| Docker remembers a login to your AWS image registry (the teardown step logs it out) | Your normal AWS settings (`~/.aws`) |
| | The repo's files (the script never edits them) |

On GitHub it creates the App, opens three demo PRs, and switches the demo repo's GitHub Actions stand-in off (the
teardown step switches it back on).

**Secrets stay on your Mac.** The AWS key and the App's private key are only ever typed into Terminal or handled by
the script. Never paste them into chat, a PR or a file in the repos.

## How to run the commands

1. Open the **Terminal** app: press **⌘ Space**, type `Terminal`, press **Return**.
2. Go to the repo folder. Paste this and press **Return**:
   ```bash
   cd path/to/bandwidth-ai-reviewer
   ```
   Every `./scripts/demo-aws.sh …` command below must be run from this folder. If you open a new Terminal window
   later, run this `cd` line again first.
3. Paste one command at a time, press **Return**, and wait until the `%` prompt comes back.
4. A green ✓ means a check passed. A red ✗ means the script stopped; read the line, fix what it says, and run the
   same command again. Re-running a step is always safe.

---

## Step 1. Check the tools (2 minutes)

First open **Docker Desktop** from Applications and wait until the whale in the menu bar stops moving. Then:

```bash
./scripts/demo-aws.sh setup
```

**What it does:** checks the AWS CLI, OpenSSL 3, the GitHub CLI and Docker are there and working, then downloads
Terraform (the tool that builds the AWS side) into `~/bwr-demo/bin`, after checking the download against HashiCorp's
published checksum.

**You should see:** green ✓ lines, ending with `Next: ./scripts/demo-aws.sh login`.

---

## Step 2. Connect to your AWS account (10 minutes)

### 2a. Make an access key for your own login, in the browser

These steps were first run on a UNC student AWS account. Student and sandbox accounts often have two limits that
matter here:
- **Only the us-west-2 (Oregon) Region.** The script uses us-west-2 for everything.
- **You can't create new users** (that's the error you got). You don't need one: make an access key for your own
  login instead.

1. Go to <https://console.aws.amazon.com> and sign in. At the top right, make sure the Region says **Oregon**
   (us-west-2); if not, click it and choose **US West (Oregon)**.
2. In the search bar at the top, type `IAM` and open **IAM**.
3. Left menu: **Users** → click `<your-aws-login>`. (If the list doesn't load, which a restrictive account policy
   can cause, click your name at the top right → **Security credentials** instead.)
4. **Security credentials** tab → scroll to **Access keys** → **Create access key**.
5. Choose **Command Line Interface (CLI)**, tick the box at the bottom, click **Next**, then **Create access key**.
6. Keep this page open. It shows the **Access key ID** (starts with `AKIA`) and the **Secret access key**. The secret
   is shown only once (click **Download .csv file** if you want a copy).

This key can do everything your login can, so keep it only in Terminal (step 2b) and delete it after the demo.

If the account belongs to someone else (a university, a course, an employer), check that a week-long deploy is fine
before step 4.

### 2b. Give the key to the script

```bash
./scripts/demo-aws.sh login
```

It asks four questions:

| Question | Answer |
| --- | --- |
| `AWS Access Key ID` | paste the `AKIA…` value |
| `AWS Secret Access Key` | paste the secret (it shows as you paste; that's normal) |
| `Default region name [us-west-2]` | just press Return |
| `Default output format [json]` | just press Return |

**What it does:** saves the key in `~/bwr-demo/aws` (not `~/.aws`). Then it checks three things: that AWS accepts the
key, how many Lambda functions your account can run at once, and that the Claude models answer (one tiny model call,
less than a cent).

**You should see:** `Logged in to account <account-id> as user/<your-aws-login>`, then the Lambda and Bedrock lines.

**If it says the Lambda limit is low** (new accounts start at 10): the demo still works, but ask AWS for more now,
since it can take up to a day. In the AWS console, search `Service Quotas` → **AWS services** → **AWS Lambda** →
**Concurrent executions** → **Request increase at account level** → enter `1000` → **Request**. Carry on meanwhile.

**If it says Bedrock refused:** turn the models on. AWS console → search `Bedrock` → open **Amazon Bedrock** (check
the Region at the top right says **Oregon**) → left menu **Model catalog** → click **Claude Sonnet 4.5**. If it
asks you to fill in Anthropic's use-case form, do that (once per account). Do the same for **Claude Haiku 4.5**. Wait
a few minutes, then check again:
```bash
./scripts/demo-aws.sh check
```

---

**Which Claude model the demo uses.** The bot normally uses Sonnet for its careful steps and Haiku for quick ones.
In the UNC student account only Haiku 4.5 worked: Sonnet needs a one-time AWS Marketplace sign-up, and the account
policy blocked that. So the demo uses Haiku 4.5 for everything by default. If your account can call Sonnet 4.5, run
`export BWR_DEMO_SMART_MODEL=us.anthropic.claude-sonnet-4-5-20250929-v1:0` and then the deploy step again.

---

## Step 3. Prepare (5 minutes)

You need one value from an AWS web page first: the address of the **AppConfig extension**, a small AWS-made add-on
that lets you switch the bot off or change its limits without redeploying.

1. Open <https://docs.aws.amazon.com/appconfig/latest/userguide/appconfig-integration-lambda-extensions-versions.html>.
2. Scroll to the table for **x86-64 platforms** (not ARM64) and find the row **US West (Oregon)**.
3. Copy the value in that row. It looks like
   `arn:aws:lambda:us-west-2:…:layer:AWS-AppConfig-Extension:NNN` (it must start with `arn:aws:lambda:us-west-2:`).

Then run this, with your email and that value (keep the single quotes around the value):

```bash
./scripts/demo-aws.sh prepare your-email@example.com 'PASTE-THE-ARN-HERE'
```

**What it does:**
- makes a private, encrypted storage bucket in your AWS account where Terraform keeps its record of what it built;
- sets low demo limits: 10 reviews a day per person, 20 per repo, 30 in total;
- downloads the AppConfig extension into `~/bwr-demo`;
- writes the demo's settings (your account number, your email for cost alarms, the low limits) to
  `~/bwr-demo/demo.tfvars`.

Your email is where AWS sends alerts: errors, and model spending over about $1.70 a day (a $50 month).
AWS's separate monthly Budgets feature is turned off for this demo, because it only runs in us-east-1.

**You should see:** four ✓ lines.

---

## Step 4. Build it in AWS (30-45 minutes, mostly waiting)

```bash
./scripts/demo-aws.sh deploy
```

It asks you to confirm: type `y` and Return.

**What it does, in three parts:**
1. Creates the image registry (where the bot's code is stored in AWS) and an encryption key. About 1 minute.
2. Builds the bot's code into a Docker image and uploads it. **10-20 minutes**: your Mac has an Apple chip and AWS
   runs Intel, so Docker has to emulate. You'll see build steps scroll by.
3. Creates everything else. **10-15 minutes**, with a running count of finished resources:
   - the public web address GitHub sends comments to;
   - the queues and the Step Functions workflow that runs a review;
   - one Lambda function per agent (one per `agents/*/manifest.yaml`);
   - the database, storage, private network, alarms and dashboard.

**You should see:** `The reviewer is live at https://….execute-api.us-west-2.amazonaws.com/webhook`.

**Then:** AWS emails you "AWS Notification - Subscription Confirmation". Click **Confirm subscription** in it, or cost
alarms won't reach you.

---

## Step 5. Create the GitHub App (5 minutes)

The App is the bot's GitHub account: `bandwidth-reviewer-dev`.

```bash
./scripts/demo-aws.sh make-app
```

**What it does:** fills in the App's settings (name, permissions, and the web address from step 4) and opens a page
in your browser with one button.

**In the browser:**
1. Make sure you're signed in to GitHub as `<your-github-user>`.
2. Click **Create the bandwidth-reviewer-dev App**.
3. On GitHub's page, click **Create GitHub App for <your-github-user>**.
4. GitHub sends you to the bandwidth-ai-reviewer repo page. Look at the **address bar**: it ends in
   `?code=SOMETHING&state=bwr`. Copy the `SOMETHING` part (everything between `code=` and `&`).

That code works **once, within one hour**.

**If GitHub says the name is already taken** (App names are unique across GitHub), pick another and run make-app with
it, for example:
```bash
./scripts/demo-aws.sh make-app bwr-dev-rishyendra
```
Then in step 8 you'll comment `@bwr-dev-rishyendra review`: always `@` plus the App's exact name.

---

## Step 6. Hand the App's secrets to AWS, and install it (5 minutes)

Paste your code in place of `SOMETHING`:

```bash
./scripts/demo-aws.sh finish-app SOMETHING
```

**What it does:**
1. Trades the code with GitHub for the App's ID, private key and webhook secret. These are saved for a moment in
   `~/bwr-demo/secrets`, which only you can read.
2. Tells AWS the App's ID.
3. Puts the private key into AWS KMS. KMS can sign with it but never hands it back to anyone. The script then checks
   that the key in AWS matches the App's key.
4. Puts the webhook secret into AWS Secrets Manager. AWS uses it to check that messages really come from GitHub.
5. Deletes the local copies, so AWS holds the only ones.

**You should see:** `Private key imported into AWS KMS, and checked: it matches`, then `Deleted the local copies`.

**Then install the App, in the browser:**
1. Open <https://github.com/settings/apps/bandwidth-reviewer-dev/installations> (or use your App's name if you changed
   it).
2. Click **Install** next to `<your-github-user>`.
3. Choose **Only select repositories**, pick **blast-radius-demo**, and click **Install**.
4. Look at the address bar of the page you land on: it ends in `/installations/12345678`. Copy that number.

---

## Step 7. Allow that installation (2 minutes)

Paste your number in place of `12345678`:

```bash
./scripts/demo-aws.sh allow 12345678
```

**What it does:** adds the installation to the bot's allow-list (the bot rejects every other installation), and
switches off the GitHub Actions stand-in in blast-radius-demo. The stand-in also answers comments starting with
`@bandwidth-reviewer`, so without this every comment would get two reviews.

---

## Step 8. Try it (10 minutes)

```bash
./scripts/demo-aws.sh prs
```

**What it does:** opens three demo PRs in blast-radius-demo (or finds them, if they're already open) and prints their
links:

| PR | What's wrong in it | Which agent should catch it |
| --- | --- | --- |
| Add the carrier client | an API key typed straight into the code | security |
| get_customer takes a region | a new required argument, while two callers weren't updated | blast-radius |
| Add a NAT gateway | an AWS resource that costs about $32 a month | infra |

**Try it:** open the first link. In the comment box at the bottom, type `@` followed by **your App's exact name**,
then `review`, and click **Comment**. For example, if your App is `bandwidth-reviewer-demo-1`:
```
@bandwidth-reviewer-demo-1 review
```
The `prs` and `status` steps print the exact line to use. A comment naming any other bot (such as
`@bandwidth-reviewer-dev`) is silently ignored.

**You should see:**
- within about 10 seconds: a comment from the bot listing the agents, and a check run near the bottom of the PR;
- a few minutes later: a review, with a comment on the line with the API key.

Try the other two PRs the same way.

**If nothing happens after 30 seconds:** first check the comment names your App exactly. Then:
```bash
./scripts/demo-aws.sh status
```
It shows the saved settings and the latest review runs. Then:
- **GitHub never sent the comment:** open `https://github.com/settings/apps/bandwidth-reviewer-dev/advanced` →
  **Recent deliveries**. No delivery for your comment means the App isn't installed on blast-radius-demo (step 6). A
  red ✗ means AWS rejected it; click it to see the response.
- **AWS got it but no review arrived:** in the AWS console, open **CloudWatch** → **Log groups**, and look at the
  newest entries in the group with `dispatcher` in its name. It says why it stopped, for example "installation not
  allowed" (redo step 7).

Tell Claude the step and the message if you're stuck.

---

## Re-running the demo on the same PR

The bot remembers what it already posted, so a second review of the same commit says "Nothing new" instead of
repeating itself. To make a PR look unreviewed again (for a rehearsal, or before the real demo):

```bash
./scripts/demo-aws.sh reset-pr 2
```

It asks you to confirm, then deletes the bot's comments and your `@…review` comments on that PR, and the bot's
records of it. The bot's earlier review summaries stay on the PR, because GitHub doesn't allow deleting a submitted
review. Then comment `@<your-app-name> review` again for a full first review.

---

## The demo itself (about 5 minutes)

1. **The problem.** Open the "Add the carrier client" PR and show the line with the API key.
2. **The trigger.** Comment `@` + your App's name + ` review`. Point out that nothing ran until someone asked.
3. **While it runs.** AWS console → **Step Functions** → the `bwr-dev-review` state machine → the newest run. The agents
   run side by side, then one step merges their findings.
4. **The result.** The review: a comment on the exact line, and a summary for the rest. The check run never blocks
   merging.
5. **No double charges.** Comment the same thing again: it replies "already reviewed" and costs nothing.
6. **Safety.**
   - The App's permissions (`https://github.com/settings/apps/bandwidth-reviewer-dev/permissions`): it can read code
     and write comments, but never push, approve or merge.
   - AWS console → **AppConfig**: the kill switch and the daily limits.
   - AWS console → **CloudWatch** → **Alarms**: the cost alarm.
7. **How it ships.** Show `.github/workflows/deploy.yml`: each merge to `main` deploys dev, and prod waits for a
   person to approve. (For the demo you deployed from your laptop. Setting up GitHub's own login to AWS for automatic
   deploys is extra work this guide skips.)

---

## Afterwards: delete it all (20 minutes)

```bash
./scripts/demo-aws.sh teardown
```

It asks you to confirm: type `y` and Return.

**What it does:** deletes every AWS resource the demo made (10-15 minutes), the stored image, the webhook secret and
the state bucket. It also logs Docker out of the registry and switches the GitHub Actions stand-in back on.

Then three things by hand:
1. **Delete the App:** `https://github.com/settings/apps/bandwidth-reviewer-dev/advanced` → **Delete GitHub App**.
2. **Delete the access key:** AWS console → **IAM** → **Users** → `<your-aws-login>` (or your name at the top right →
   **Security credentials**) → the key → **Actions** → **Deactivate**, then **Delete**.
3. **Delete the demo folder:**
   ```bash
   rm -rf ~/bwr-demo
   ```

The two KMS keys are only scheduled for deletion: AWS always waits before deleting a key, and this setup asks for 30
days. That costs at most a couple of dollars, and it means a key deleted by mistake can still be recovered.

## Where the script keeps things

All in `~/bwr-demo`:

| Path | What |
| --- | --- |
| `settings.env` | values remembered between steps (account number, App ID, installation number) |
| `demo.tfvars`, `images.tfvars.json`, `flags.json` | the demo's Terraform settings, the uploaded image, the demo limits |
| `terraform-apply.log`, `docker-build.log`, `terraform-destroy.log` | full output of the long steps, for when something fails |
| `aws/` | the AWS key for this demo |
| `bin/terraform` | the private copy of Terraform |
