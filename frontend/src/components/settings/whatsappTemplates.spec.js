import { describe, it, expect } from "vitest";
import { slotCount } from "@/components/settings/whatsappTemplates";

// The new-template and test dialogs show one box per variable. A wrong count means the
// user cannot fill a template in, or Meta rejects it for a missing example.
describe("slotCount", () => {
	it("counts distinct variables, spaces allowed, repeats once", () => {
		expect(slotCount("Hi {{1}}, {{ 2 }} and {{1}} again")).toBe(2);
		expect(slotCount("No variables")).toBe(0);
		expect(slotCount("")).toBe(0);
	});
});
