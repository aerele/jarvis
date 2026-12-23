import { ref } from "vue";

// The "first routine" offer shows twice, above the composer and in the agent panel. Whichever
// answers it bumps this, so the other reads the server again at once.
export const routineOfferChanged = ref(0);
