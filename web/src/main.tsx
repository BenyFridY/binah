import "./estilo.css";
import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter, Route, Routes } from "react-router-dom";
import { Carteira } from "./paginas/Carteira";
import { Dossie } from "./paginas/Dossie";

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <BrowserRouter>
      <Routes>
        <Route path="/" element={<Carteira />} />
        <Route path="/empresas/:codigoCvm" element={<Dossie />} />
      </Routes>
    </BrowserRouter>
  </React.StrictMode>,
);
