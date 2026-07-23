import "@fontsource/ibm-plex-sans/400.css";
import "@fontsource/ibm-plex-sans/500.css";
import "@fontsource/ibm-plex-sans/600.css";
import "@fontsource/ibm-plex-mono/400.css";
import "@fontsource/ibm-plex-mono/600.css";
import "./estilo.css";
import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter, Route, Routes } from "react-router-dom";
import { TopBar } from "./Marca";
import { Carteira } from "./paginas/Carteira";
import { Dossie } from "./paginas/Dossie";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <BrowserRouter>
      <TopBar />
      <Routes>
        <Route path="/" element={<Carteira />} />
        <Route path="/empresas/:codigoCvm" element={<Dossie />} />
      </Routes>
    </BrowserRouter>
  </React.StrictMode>,
);
