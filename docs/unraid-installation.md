# RipAudit on Unraid

RipAudit is not listed in Community Applications. Install it from its template.

## Already running RipAudit

Set **Repository** to `ghcr.io/justuspost/ripaudit:latest`. If it already is, no setting has to change.

1. On the Docker tab, turn on **Advanced View** if you want to see the version.
2. Select **Check for Updates**.
3. Select **apply update** beside RipAudit.

After updating from 0.2.x:

- Sign in once on the new sign-in page with your existing password. Later updates keep you signed in.
- RipAudit no longer runs as root. It runs as `nobody:users` (99:100) and takes over its own appdata files. If your movies are not readable by that user, they appear under Errors as unreadable. In that case, add the variables `PUID` and `PGID` with a user that can read them.
- The limits are stricter, so expect more files under Gaps. Change them under Settings > Runtime limits.

## New install

1. Open the Unraid terminal and save the template:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/justuspost/RipAudit/main/unraid/ripaudit.xml \
     -o /boot/config/plugins/dockerMan/templates-user/my-RipAudit.xml
   ```

2. On the Docker tab, select **Add Container** and choose **RipAudit** as the template.
3. Set **Media** to the share that holds your movies. Keep it read-only.
4. Select **Apply**, then open the WebUI.
5. Get the setup token:

   ```bash
   cat /mnt/user/appdata/ripaudit/config/setup-token
   ```

6. Enter the token, a password, and your Plex and TMDB details. Use the test buttons, then start a scan from Scans.

## Paths

RipAudit opens files at the path Plex reports. If Plex uses `/data/movies` and RipAudit has the same share at `/data`, nothing else is needed. If Plex uses a different path, such as `/movies`, add a line under Settings > Files:

```text
/movies => /data/movies
```

## Go back to an earlier version

Set **Repository** to a version, such as `ghcr.io/justuspost/ripaudit:0.2.3`, and select **Apply**. The earlier version reads the same folders. Set it back to `:latest` to receive updates again.

## Back up

Stop RipAudit and copy `/mnt/user/appdata/ripaudit`. It holds your Plex and TMDB tokens, so keep the copy private.
