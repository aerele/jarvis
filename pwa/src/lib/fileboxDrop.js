// Send each picked file to the File Box, one at a time, so a failure names its own
// file and the other files still go. Returns {added: [conversation id], failed:
// [{name, reason}]}.
import { errorText } from "./errorText.js";
import { uploadFailureCopy } from "../../../jarvis/public/js/shared/chat_failure_copy.mjs";

export async function dropFiles(files, { upload, drop }) {
	const added = [];
	const failed = [];
	for (const file of files) {
		try {
			const up = await upload(file);
			const r = await drop(up.file_url, up.file_name, up.name);
			if (r?.ok === false) {
				failed.push({
					name: file.name,
					reason: r.reason || "Jarvis couldn't take that file.",
				});
			} else {
				added.push(r?.conversation_id || "");
			}
		} catch (e) {
			const reason =
				e?.serverReason === undefined
					? errorText(e, "Could not add that file to the File Box.")
					: uploadFailureCopy(e, file.name);
			failed.push({ name: file.name, reason });
		}
	}
	return { added, failed };
}
